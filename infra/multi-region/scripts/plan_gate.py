"""Check a regional saved-plan JSON against its scoped Terraform request."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re

BASE = "module.regional."
PROTECTED = {BASE + "aws_instance.server", BASE + "aws_instance.baseline_worker"}
ALLOWED_BOOTSTRAP = {
    "aws_vpc.regional", "aws_subnet.public", "aws_internet_gateway.regional",
    "aws_route_table.regional", "aws_route.internet", "aws_route_table_association.public",
    "aws_security_group.nodes", "aws_security_group.edge", "aws_vpc_security_group_ingress_rule.flannel",
    "aws_vpc_security_group_ingress_rule.edge_https", "aws_vpc_security_group_egress_rule.local_nodes",
    "aws_vpc_security_group_egress_rule.https", 'aws_vpc_security_group_ingress_rule.nodes_tcp["6443"]',
    'aws_vpc_security_group_ingress_rule.nodes_tcp["10250"]',
    "aws_instance.server", "aws_instance.baseline_worker", "aws_eip.server",
}
REGIONS = {"ap-southeast-1": "singapore", "ap-south-1": "mumbai", "ap-northeast-1": "tokyo"}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def gate(plan, request, *, now=None):
    now = now or datetime.now(timezone.utc)
    region, cluster = request["aws_region"], request["cluster_id"]
    require(request["schema_version"] == 1 and REGIONS.get(region) == cluster and cluster in REGIONS.values(),
            "wrong regional contract")
    require(str(plan["format_version"]).split(".")[0] == "1"
            and plan.get("complete", False) and not plan.get("errored") and not plan.get("resource_drift"),
            "plan is incomplete, is drifted or cannot be applied")
    require(plan["configuration"]["provider_config"]["aws"]["expressions"]["region"]["constant_value"] == region,
            "saved plan uses the wrong regional provider")
    tfvars = request["tfvars"]
    actual = {name: var["value"] for name, var in plan["variables"].items()}
    require(actual == tfvars, "plan input differs from the approved request")
    approval, capacity = tfvars["approval"], tfvars["capacity"]
    require(re.fullmatch(r"[0-9a-f]{64}", approval["id"])
            and now < datetime.fromisoformat(approval["valid_until"]), "approval expired or invalid")
    require(datetime.fromisoformat(capacity["checked_at"]) <= now < datetime.fromisoformat(capacity["valid_until"]),
            "quota observation is stale or future-dated")
    require(0 <= approval["total_microusd"] <= approval["total_cap_microusd"]
            and approval["incremental_microusd"] <= approval["incremental_cap_microusd"],
            "approved cost cap exceeded")
    old = set(approval["current_extra_workers"])
    desired = set(tfvars["extra_workers"])
    action = approval["add"], approval["remove"]
    add, remove = action
    require(all(re.fullmatch(rf"{cluster}-worker-(0[2-9]|[12][0-9]|3[0-2])", key) for key in old | desired)
            and desired - old == ({add} if add else set()) and old - desired == ({remove} if remove else set())
            and not (add and remove), "worker keys or action differ from approved scope")
    required = 4 + 2 * max(len(old), len(desired))
    require(required + capacity["other_vcpu"] + capacity["reserved_vcpu"] <= capacity["quota_vcpu"], "quota exceeded")
    changed = {}
    instances = {}
    protected_seen = set()
    for item in plan["resource_changes"]:
        if item.get("mode", "managed") != "managed":
            continue
        addr, change = item["address"], item["change"]
        actions = change["actions"]
        if addr in PROTECTED:
            require(actions in (["no-op"], ["create"]), "protected server or last worker change")
            require(request["mode"] != "scale" or actions == ["no-op"] and change.get("before"),
                    "the scale plan must retain both baseline instances")
            protected_seen.add(addr)
        before = change.get("before")
        if item["type"] == "aws_instance" and before and addr != BASE + "aws_instance.server":
            key = f"{cluster}-worker-01" if addr in PROTECTED else item["index"]
            instances[key] = before["id"]
        if actions != ["no-op"]:
            require(addr not in changed and actions in (["create"], ["delete"]), "replacement or unscoped update")
            changed[addr] = actions[0]

    require(protected_seen == PROTECTED and (not changed or plan.get("applyable")),
            "plan is missing its fixed baseline or cannot be applied")
    if request["mode"] == "bootstrap":
        require(not old and not desired and not any(action) and not instances, "bootstrap must establish the fixed baseline")
        require(changed == {BASE + address: "create" for address in ALLOWED_BOOTSTRAP},
                "bootstrap change differs from the declared baseline")
    elif request["mode"] == "scale":
        require(instances == request["current_workers"], "plan instance identities differ from the approved inventory")
        require(set(instances) == old | {f"{cluster}-worker-01"}, "current stable worker keys differ")
        expected = {BASE + f'aws_instance.worker["{add or remove}"]': "create" if add else "delete"} if any(action) else {}
        require(changed == expected, "saved plan includes changes outside the exact worker action")
        if remove:
            receipt = request["drain"]
            require(receipt["status"] == "DRAIN_VERIFIED" and receipt["plan_id"] == approval["id"]
                    and receipt["cluster_id"] == cluster and receipt["worker_key"] == remove
                    and receipt["instance_id"] == instances[remove] == approval["drained_instance_id"]
                    and receipt["node_uid"] and re.fullmatch(r"[0-9a-f]{64}", receipt["evidence_hash"])
                    and datetime.fromisoformat(receipt["checked_at"]) <= now
                    < datetime.fromisoformat(receipt["valid_until"]), "missing or stale exact-node drain receipt")
    else:
        raise ValueError("unknown infrastructure operation")
    return {"changed": changed, "apply_required": bool(changed), "aws_region": region, "approval_id": approval["id"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan_json", type=Path)
    parser.add_argument("request", type=Path)
    args = parser.parse_args()
    try:
        raw = args.plan_json.read_bytes()
        result = gate(json.loads(raw), json.loads(args.request.read_bytes()))
        result["plan_json_sha256"] = hashlib.sha256(raw).hexdigest()
        print(json.dumps(result, sort_keys=True))
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        parser.exit(2, "Plan rejected: invalid, expired or out-of-scope regional plan\n")


if __name__ == "__main__":
    main()

