"""Bind an exact pilot teardown plan and state to a separate operator approval."""

import argparse
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from plan_gate import ALLOWED_BOOTSTRAP, BASE, PROTECTED, REGIONS, require


PEERING_ADDRESSES = {
    f"module.{spoke}.{address}"
    for spoke in ("mumbai", "tokyo")
    for address in (
        "aws_vpc_peering_connection.regional", "aws_vpc_peering_connection_accepter.regional",
        "aws_route.hub_to_spoke", "aws_route.spoke_to_hub",
        'aws_vpc_security_group_ingress_rule.from_management["6443"]',
        'aws_vpc_security_group_ingress_rule.from_management["9443"]',
        'aws_vpc_security_group_egress_rule.to_regional_api["6443"]',
        'aws_vpc_security_group_egress_rule.to_regional_api["9443"]',
    )
}
TAGGED_REGIONAL_TYPES = {
    "aws_eip", "aws_instance", "aws_internet_gateway", "aws_route_table",
    "aws_security_group", "aws_subnet", "aws_vpc",
}


def timestamp(value):
    result = datetime.fromisoformat(value)
    require(result.utcoffset() == timedelta(0), "teardown timestamps must be UTC")
    return result


def state_identities(state):
    identities = {}
    for resource in state["resources"]:
        if resource["mode"] != "managed":
            continue
        base = f'{resource["module"]}.' if resource.get("module") else ""
        base += f'{resource["type"]}.{resource["name"]}'
        for instance in resource["instances"]:
            suffix = f'[{json.dumps(instance["index_key"])}]' if "index_key" in instance else ""
            address = base + suffix
            resource_id = instance["attributes"]["id"]
            require(not instance.get("deposed") and address not in identities and isinstance(resource_id, str)
                    and resource_id, "ambiguous state resource identity")
            identities[address] = resource_id
    return identities


def has_unknown(value):
    if isinstance(value, dict):
        return any(has_unknown(item) for item in value.values())
    if isinstance(value, list):
        return any(has_unknown(item) for item in value)
    return value is True


def gate(plan, state, request, *, now=None, window_key=None):
    now = now or datetime.now(timezone.utc)
    stage, scope = request["stage"], request["scope"]
    region = next((region for region, cluster in REGIONS.items() if cluster == scope), None)
    peering = scope == "peering"
    require(request["schema_version"] == 1 and stage in {"unlock", "destroy"}
            and (region or peering and stage == "destroy"), "unexpected pilot teardown scope")
    require(re.fullmatch(r"[0-9]{8}0336", request["aws_account_id"])
            and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", request["run_id"])
            and re.fullmatch(r"[0-9a-f]{40}", request["config_revision"]), "invalid pilot run identity")
    start, expiry = timestamp(request["t0_utc"]), timestamp(request["expires_utc"])
    ceiling = start + timedelta(hours=8)
    if request.get("pilot_window"):
        require(window_key is not None, "verified pilot window key is required")
        from integration.pilot_window import verified_window

        window = verified_window(request["pilot_window"], key=window_key, now=now, stage="cleanup", identity=request)
        require(window.t0_utc == start, "pilot T0 differs from the signed window")
        ceiling = window.expires_utc
    require(start <= now < expiry <= ceiling, "pilot outside its approved window")
    require(isinstance(state["serial"], int) and state["serial"] >= 0
            and state["serial"] == request["state_serial"]
            and state["lineage"] and state["lineage"] == request["state_lineage"], "state boundary mismatch")
    allowed_addresses = PEERING_ADDRESSES if peering else {BASE + item for item in ALLOWED_BOOTSTRAP}
    resources = request["resources"]
    expected_addresses = set(resources)
    require(expected_addresses and expected_addresses <= allowed_addresses and state_identities(state) == resources,
            "state contains unapproved IDs or an extra worker not yet scaled in")

    require(str(plan["format_version"]).split(".")[0] == "1" and plan.get("complete") is True
            and plan.get("applyable") is True and not plan.get("errored")
            and not plan.get("resource_drift") and not plan.get("deferred_changes"), "plan is not clean and applyable")
    providers = plan["configuration"]["provider_config"]
    expected_providers = {"aws": region}
    if peering:
        expected_providers = {"aws": "ap-southeast-1", "aws.mumbai": "ap-south-1", "aws.tokyo": "ap-northeast-1"}
    require(all(providers[key]["expressions"]["region"]["constant_value"] == expected_region
                for key, expected_region in expected_providers.items())
            and all(config["full_name"] == "registry.terraform.io/hashicorp/aws" for config in providers.values()),
            "plan provider scope mismatch")
    touched = set()
    observed = set()
    for item in plan["resource_changes"]:
        address = item["address"]
        change = item["change"]
        before, after = change["before"], change["after"]
        require(item["mode"] == "managed" and address in resources and address not in observed
                and before and before.get("id") == resources[address]
                and not item.get("previous_address") and not item.get("deposed"), "unexpected resource identity")
        observed.add(address)
        resource_type = item["type"]
        if resource_type in TAGGED_REGIONAL_TYPES or resource_type.startswith("aws_vpc_peering_connection"):
            tags = {"Project": "NT548", "Environment": "mvp"}
            if not peering:
                tags.update(Region=region, Cluster=scope)
            require(tags.items() <= before.get("tags", {}).items(), "required pilot tags are missing")
        if address == BASE + "aws_eip.server" and before.get("instance"):
            require(before["instance"] == resources.get(BASE + "aws_instance.server"), "EIP attached outside scope")
        if stage == "unlock":
            if address in PROTECTED and before.get("disable_api_termination") is True:
                require(change["actions"] == ["update"]
                        and after == dict(before, disable_api_termination=False)
                        and not has_unknown(change.get("after_unknown", {})), "unapproved baseline unlock")
                touched.add(address)
            else:
                require(change["actions"] == ["no-op"] and after == before, "unlock contains another change")
        else:
            require(change["actions"] == ["delete"] and after is None, "teardown permits only exact deletes")
            if address in PROTECTED:
                require(before.get("disable_api_termination") is False, "EC2 termination protection is still set")
            touched.add(address)
    require(observed == expected_addresses and touched and
            (stage == "unlock" or touched == expected_addresses), "incomplete teardown plan")
    return {"scope": scope, "stage": stage, "resources": {key: resources[key] for key in sorted(touched)}}


def read_command(*args):
    env = {key: value for key, value in os.environ.items()
           if key not in {"NT548_TEARDOWN_KEY", "NT548_PILOT_WINDOW_KEY"}}
    return subprocess.run(args, check=True, capture_output=True, timeout=30, env=env).stdout


def state_fingerprint(raw):
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

    state = json.loads(raw)
    checks = state.get("check_results")
    if isinstance(checks, list):
        normalized = []
        for check in checks:
            objects = check.get("objects")
            if isinstance(objects, list):
                check = {**check, "objects": sorted(objects, key=canonical)}
            normalized.append(check)
        state["check_results"] = sorted(normalized, key=canonical)
    return sha256(canonical(state).encode()).hexdigest()


def binding(binary, state, request):
    state_raw = state.read_bytes()
    binary_hash = sha256(binary.read_bytes()).hexdigest()
    plan_raw = read_command("terraform", "show", "-json", str(binary.resolve()))
    require(sha256(binary.read_bytes()).hexdigest() == binary_hash, "saved plan changed during inspection")
    key = os.environ.get("NT548_PILOT_WINDOW_KEY")
    result = gate(json.loads(plan_raw), json.loads(state_raw), request, window_key=bytes.fromhex(key) if key else None)
    return {**result, "request": request, "state_sha256": state_fingerprint(state_raw),
            "plan_sha256": binary_hash,
            "plan_json_sha256": sha256(plan_raw).hexdigest()}


def confirm_live_boundary(result):
    caller = json.loads(read_command("aws", "sts", "get-caller-identity", "--region", "ap-southeast-1",
                                     "--output", "json", "--no-cli-pager"))
    require(caller["Account"] == result["request"]["aws_account_id"]
            and ":assumed-role/" in caller["Arn"], "wrong AWS operator identity")
    require(state_fingerprint(read_command("terraform", "state", "pull")) == result["state_sha256"],
            "live backend state changed since the teardown plan was reviewed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary_plan", type=Path)
    parser.add_argument("state_snapshot", type=Path)
    parser.add_argument("request", type=Path)
    approval_mode = parser.add_mutually_exclusive_group()
    approval_mode.add_argument("--approval", type=Path, help="Verify a signed approval and current live state")
    approval_mode.add_argument("--sign-reviewed-binding", type=Path, help="Sign the exact owner-reviewed binding")
    args = parser.parse_args()
    try:
        request = json.loads(args.request.read_bytes())
        require(os.environ.get("NT548_AWS_ACCOUNT_ID") == request["aws_account_id"], "wrong runner AWS account")
        result = binding(args.binary_plan, args.state_snapshot, request)
        if args.sign_reviewed_binding:
            from integration.evidence import sign

            require(os.environ.get("NT548_TEARDOWN_REVIEWED") == "yes"
                    and json.loads(args.sign_reviewed_binding.read_bytes()) == result, "binding was not reviewed")
            confirm_live_boundary(result)
            now = datetime.now(timezone.utc)
            result = sign(result, kind="teardown-approval", key=os.environ["NT548_TEARDOWN_KEY"].encode(),
                          now=now, expires=min(now + timedelta(minutes=10), timestamp(request["expires_utc"])))
        elif args.approval:
            # Reuse the approved App release's evidence format on the protected runner.
            from integration.evidence import verify

            approval = verify(json.loads(args.approval.read_bytes()), kind="teardown-approval",
                              key=os.environ["NT548_TEARDOWN_KEY"].encode(), now=datetime.now(timezone.utc),
                              max_age=timedelta(minutes=10))
            require(approval == result, "approval does not cover this exact saved plan and current state")
            confirm_live_boundary(result)
        print(json.dumps(result, sort_keys=True))
    except (OSError, KeyError, ValueError, TypeError, AttributeError, ImportError, subprocess.SubprocessError):
        parser.exit(2, "Teardown rejected: invalid state, plan, scope, or approval\n")


if __name__ == "__main__":
    main()
