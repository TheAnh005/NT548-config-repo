"""Offline pilot teardown tests. All resource IDs are synthetic."""

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra/multi-region/scripts"))

from teardown_gate import ALLOWED_BOOTSTRAP, BASE, PEERING_ADDRESSES, PROTECTED, confirm_live_boundary, gate, state_fingerprint


NOW = datetime(2026, 12, 18, 4, tzinfo=timezone.utc)
TAGS = {"Project": "NT548", "Environment": "mvp", "Region": "ap-southeast-1", "Cluster": "singapore"}
SERVER = BASE + "aws_instance.server"
WORKER = BASE + "aws_instance.baseline_worker"


def scenario(stage="destroy", scope="singapore", subset=None):
    addresses = subset if subset else (
        PEERING_ADDRESSES if scope == "peering" else {BASE + item for item in ALLOWED_BOOTSTRAP}
    )
    resources, objects, changes = {}, {}, []
    for index, address in enumerate(sorted(addresses)):
        module, kind, name, key = re.fullmatch(
            r"(module\.\w+)\.(aws_\w+)\.(\w+)(?:\[\"(\w+)\"\])?", address
        ).groups()
        resource_id = f"synthetic-{index}"
        resources[address] = resource_id
        before = {"id": resource_id, "tags": TAGS.copy()}
        if address in PROTECTED:
            before["disable_api_termination"] = stage == "unlock"
        item = {"attributes": before}
        if key:
            item["index_key"] = key
        obj = objects.setdefault((module, kind, name), {"mode": "managed", "module": module,
                                 "type": kind, "name": name, "instances": []})
        obj["instances"].append(item)
        if stage == "destroy":
            actions, after = ["delete"], None
        elif address in PROTECTED:
            actions, after = ["update"], dict(before, disable_api_termination=False)
        else:
            actions, after = ["no-op"], deepcopy(before)
        changes.append({"mode": "managed", "address": address, "type": kind,
                        "change": {"actions": actions, "before": before, "after": after}})
    provider_regions = {"aws": "ap-southeast-1"}
    if scope == "peering":
        provider_regions.update({"aws.mumbai": "ap-south-1", "aws.tokyo": "ap-northeast-1"})
    providers = {name: {"full_name": "registry.terraform.io/hashicorp/aws",
                         "expressions": {"region": {"constant_value": region}}}
                 for name, region in provider_regions.items()}
    plan = {"format_version": "1.2", "complete": True, "applyable": True,
            "configuration": {"provider_config": providers}, "resource_changes": changes}
    state = {"serial": 4, "lineage": "fixture-lineage", "resources": list(objects.values())}
    request = {"schema_version": 1, "scope": scope, "stage": stage, "aws_account_id": "123456780336",
               "run_id": "synthetic-pilot", "config_revision": "1" * 40, "resources": resources,
               "state_serial": 4, "state_lineage": state["lineage"], "t0_utc": "2026-12-18T00:00:00+00:00",
               "expires_utc": "2026-12-18T08:00:00+00:00"}
    return plan, state, request


class TeardownTests(unittest.TestCase):
    def test_extension_requires_signed_window_key(self):
        plan, state, request = scenario()
        request["expires_utc"] = "2026-12-18T10:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "approved window"):
            gate(plan, state, request, now=NOW)
        request["pilot_window"] = {"signature": "fixture"}
        with self.assertRaisesRegex(ValueError, "verified pilot window key"):
            gate(plan, state, request, now=NOW)

    def test_unlock_only_removes_protection_from_known_instances(self):
        plan, state, request = scenario("unlock")
        self.assertEqual(set(gate(plan, state, request, now=NOW)["resources"]), {SERVER, WORKER})

    def test_destroy_accepts_exact_regional_peering_and_partial_state(self):
        for name, subset in (("singapore", None), ("peering", None), ("singapore", {SERVER})):
            with self.subTest(scope=name, partial=bool(subset)):
                plan, state, request = scenario(scope=name, subset=subset)
                self.assertEqual(gate(plan, state, request, now=NOW)["resources"], request["resources"])

    def test_rejects_nonmatching_ids_tags_and_foreign_eip_attachment(self):
        for field, bad in (("id", "other"), ("tags", {}), ("instance", "i-other")):
            plan, state, request = scenario()
            resource = next(item for item in plan["resource_changes"] if item["type"] == "aws_eip")
            resource["change"]["before"] = dict(resource["change"]["before"], **{field: bad})
            with self.subTest(field=field), self.assertRaises(ValueError):
                gate(plan, state, request, now=NOW)

    def test_rejects_protected_delete_and_extra_worker(self):
        plan, state, request = scenario()
        instance = next(item for item in plan["resource_changes"] if item["address"] == SERVER)
        instance["change"]["before"]["disable_api_termination"] = True
        with self.assertRaises(ValueError):
            gate(plan, state, request, now=NOW)
        plan, state, request = scenario(subset={BASE + 'aws_instance.worker["02"]'})
        with self.assertRaises(ValueError):
            gate(plan, state, request, now=NOW)

    def test_rejects_stale_state_or_pilot_window(self):
        plan, state, request = scenario()
        with self.assertRaises(ValueError):
            gate(plan, dict(state, serial=5), request, now=NOW)
        with self.assertRaises(ValueError):
            gate(plan, state, request, now=NOW.replace(hour=8))

    def test_rejects_replacement_unknown_values_and_incomplete_plan(self):
        plan, state, request = scenario("unlock", subset={SERVER})
        change = plan["resource_changes"][0]["change"]
        change["after_unknown"] = {"root_block_device": [{"size": True}]}
        with self.assertRaises(ValueError):
            gate(plan, state, request, now=NOW)
        plan, state, request = scenario()
        plan["resource_changes"][0]["change"]["actions"] = ["delete", "create"]
        with self.assertRaises(ValueError):
            gate(plan, state, request, now=NOW)
        plan, state, request = scenario()
        plan["resource_changes"].pop()
        with self.assertRaises(ValueError):
            gate(plan, state, request, now=NOW)

    def test_live_boundary_rejects_wrong_account_or_state(self):
        current = b'{"serial":1,"lineage":"synthetic","resources":[]}'
        owner = {"Account": "123456780336", "Arn": "arn:aws:sts::123456780336:assumed-role/pilot/runner"}
        result = {"request": {"aws_account_id": owner["Account"]}, "state_sha256": state_fingerprint(current)}
        with patch("teardown_gate.read_command", side_effect=[json.dumps(owner), current]):
            confirm_live_boundary(result)
        changed = b'{"serial":2,"lineage":"synthetic","resources":[]}'
        with patch("teardown_gate.read_command", side_effect=[json.dumps(owner), changed]):
            with self.assertRaises(ValueError):
                confirm_live_boundary(result)
        other = json.dumps(dict(owner, Account="123456780337"))
        with patch("teardown_gate.read_command", return_value=other) as read:
            with self.assertRaises(ValueError):
                confirm_live_boundary(result)
            read.assert_called_once()

    def test_fingerprint_normalizes_only_check_result_order(self):
        state = {"serial": 1, "lineage": "synthetic", "resources": [{"id": "vpc-test"}],
                 "check_results": [
                     {"config_addr": "var.approval", "objects": [
                         {"object_addr": "var.approval", "status": "pass"},
                         {"object_addr": "var.capacity", "status": "pass"}]},
                     {"config_addr": "aws_vpc.regional", "objects": None},
                 ]}
        fingerprint = state_fingerprint(json.dumps(state))
        state["check_results"][0]["objects"].reverse()
        state["check_results"].reverse()
        self.assertEqual(state_fingerprint(json.dumps(state)), fingerprint)
        changed = deepcopy(state)
        changed["check_results"][1]["objects"][0]["status"] = "fail"
        self.assertNotEqual(state_fingerprint(json.dumps(changed)), fingerprint)
        state["resources"][0]["id"] = "vpc-other"
        self.assertNotEqual(state_fingerprint(json.dumps(state)), fingerprint)


if __name__ == "__main__":
    unittest.main()
