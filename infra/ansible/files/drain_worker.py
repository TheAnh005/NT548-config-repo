#!/usr/bin/python3
"""Cordon and evict one exact approved k3s worker, then emit a short-lived receipt."""
import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import subprocess


def kubectl(*args):
    return subprocess.check_output(["/usr/local/bin/k3s", "kubectl", *args], text=True, timeout=340)


def obj(command, *args):
    return json.loads(command(*args, "-o", "json"))


def drain(command, cluster, key, instance, provider, uid, plan_id, gate_hash):
    if (not re.fullmatch(rf"{re.escape(cluster)}-worker-(0[2-9]|[12][0-9]|3[0-2])", key)
            or not provider.endswith("/" + instance) or not uid
            or not all(re.fullmatch(r"[0-9a-f]{64}", digest) for digest in (plan_id, gate_hash))):
        raise ValueError("invalid or protected worker")
    def target():
        data = obj(command, "get", "node", key)
        labels = data["metadata"]["labels"]
        if (data["metadata"]["uid"] != uid or data["spec"]["providerID"] != provider
                or labels.get("platform.nt548/pool") != cluster or labels.get("platform.nt548/cluster-id") != cluster):
            raise ValueError("Kubernetes identity differs from the approved worker")
        return data

    target()
    survivors = obj(command, "get", "nodes", "-l", f"platform.nt548/pool={cluster}")["items"]
    if not any(node["metadata"]["name"] != key and not node["spec"].get("unschedulable")
               and any(c["type"] == "Ready" and c["status"] == "True" for c in node["status"]["conditions"])
               for node in survivors):
        raise ValueError("no Ready and schedulable worker remains")
    command("cordon", key)
    target()
    command("drain", key, "--ignore-daemonsets", "--timeout=300s")
    if not target()["spec"].get("unschedulable"):
        raise ValueError("worker is no longer cordoned")
    pods = obj(command, "get", "pods", "--all-namespaces", "--field-selector", f"spec.nodeName={key}")["items"]
    blockers = [pod for pod in pods
                if pod["status"]["phase"] not in ("Succeeded", "Failed")
                and "kubernetes.io/config.mirror" not in pod["metadata"].get("annotations", {})
                and not any(owner.get("kind") == "DaemonSet" and owner.get("controller", False)
                            for owner in pod["metadata"].get("ownerReferences", []))]
    if blockers:
        raise ValueError("blocking Pods are still assigned to the worker")
    now = datetime.now(timezone.utc)
    proof = {"schema_version": 1, "status": "DRAIN_VERIFIED", "plan_id": plan_id, "cluster_id": cluster,
             "worker_key": key, "instance_id": instance, "node_uid": uid, "checked_at": now.isoformat(),
             "valid_until": (now + timedelta(minutes=5)).isoformat()}
    proof["evidence_hash"] = hashlib.sha256(json.dumps(
        {"receipt": proof, "traffic_capacity_evidence": gate_hash}, sort_keys=True,
    ).encode()).hexdigest()
    return proof


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("cluster", "key", "instance", "provider", "uid", "plan_id", "gate_hash"):
        parser.add_argument(key)
    args = parser.parse_args()
    try:
        print(json.dumps(drain(kubectl, **vars(args))))
    except (ValueError, KeyError, TypeError, subprocess.SubprocessError):
        parser.exit(2, "Drain refused or incomplete; inspect workload state before retrying or uncordoning\n")


if __name__ == "__main__":
    main()

