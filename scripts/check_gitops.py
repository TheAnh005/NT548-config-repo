"""Validate GitOps artifacts without contacting Git, Kubernetes or AWS."""
import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator, ValidationError

ROOT = Path(__file__).resolve().parents[1]
REGIONS = {"ap-southeast-1", "ap-south-1", "ap-northeast-1"}
AREAS = {"intents": ("deployment-intent", 1), "promoted": ("promoted-workload", 2),
         "calibration": ("calibration-values", 1)}


def unique_keys(entries):
    obj = {}
    for key, value in entries:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def load(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)


def verify(condition, reason):
    if not condition:
        raise ValueError(reason)


def require_workload(workload):
    verify(workload["aws_region"] in REGIONS and workload["worker_selector"], "invalid region or worker selector")
    verify(workload["cpu_mcpu"] <= workload["cpu_limit_mcpu"]
           and workload["memory_mib"] <= workload["memory_limit_mib"], "request exceeds limit")
    service = workload["service_id"]
    verify(service not in {"default", "argocd", "monitoring", "placement-optimiser"} and not service.startswith("kube-"),
           "reserved workload namespace")


def verify_intent(path, intent):
    plan = intent["plan"]
    receipt = intent["validation"]
    plan_id = intent["plan_id"]
    unsigned = {key: value for key, value in plan.items() if key != "plan_id"}
    digest = hashlib.sha256(json.dumps(
        unsigned, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False,
    ).encode()).hexdigest()
    verify(path.stem == plan_id == plan["plan_id"] == receipt["plan_id"] == digest, "plan ID or hash mismatch")
    verify(intent["snapshot_id"] == plan["snapshot_id"] == receipt["snapshot_id"], "snapshot ID mismatch")
    verify(intent["base_revision"] == plan["base_revision"], "base revision mismatch")
    verify(receipt["status"] == "VALIDATED" and not receipt["errors"], "validation receipt did not pass")
    verify(datetime.fromisoformat(plan["created_at"]) <= datetime.fromisoformat(receipt["checked_at"])
           < datetime.fromisoformat(intent["valid_until"]), "invalid intent validity window")

    workers, workloads, routing = intent["workers"], intent["workloads"], intent["routing"]
    verify(set(workers) == set(workloads) == set(plan["worker_counts"]) and len(workers) == 3, "cluster set mismatch")
    verify(set(routing) == set(plan["routes"]), "service set mismatch")
    if routing:
        verify(set(routing) == set(plan["allocations"]), "service set mismatch")
    else:
        verify(plan["objective"][1] == 0 and plan["cost"]["usage_microusd"] == 0,
               "resource-only intent cannot declare routing costs or a latency objective")
    expected = {}
    for service_id, regions in plan["allocations"].items():
        for cluster_id, nodes in regions.items():
            verify(cluster_id in workers and nodes and set(nodes) <= set(workers[cluster_id]), "unknown worker")
            expected[cluster_id, service_id] = sum(nodes.values())
    actual = {}
    region_by_cluster = {}
    for cluster_id, members in workloads.items():
        node_ids = workers[cluster_id]
        verify(len(set(node_ids)) == len(node_ids) == plan["worker_counts"][cluster_id], "worker count mismatch")
        for service_id, workload in members.items():
            require_workload(workload)
            verify(workload["cluster_id"] == cluster_id and workload["service_id"] == service_id,
                   "workload identity mismatch")
            regional = region_by_cluster.setdefault(cluster_id, workload["aws_region"])
            verify(regional == workload["aws_region"], "cluster has multiple AWS regions")
            actual[cluster_id, service_id] = workload["replicas"]
    verify(len(set(region_by_cluster.values())) == len(region_by_cluster), "AWS region assigned to multiple clusters")
    verify(actual == expected, "replica allocation mismatch")
    for service_id, weights in routing.items():
        verify(set(weights) <= set(workers) and sum(weights.values()) == 100, "invalid routing group")
        verify(all((cluster_id, service_id) in actual for cluster_id, weight in weights.items() if weight),
               "traffic targets a region without replicas")


def verify_promoted(path, promotion, intents):
    cluster, service = path.parent.name, path.stem
    intent = intents.get(promotion["plan_id"])
    evidence = promotion["evidence"]
    verify(intent is not None, "missing source intent")
    verify(cluster == promotion["cluster_id"] == evidence["cluster_id"]
           and service == promotion["service_id"] == evidence["service_id"], "promotion identity mismatch")
    verify(promotion["snapshot_id"] == evidence["snapshot_id"] == intent["snapshot_id"]
           and evidence["plan_id"] == intent["plan_id"], "promotion references another plan or snapshot")
    workload = intent["workloads"].get(cluster, {}).get(service)
    verify(workload is not None and workload == promotion["workload"], "promoted workload differs from validated intent")
    verify(promotion["aws_region"] == workload["aws_region"]
           and evidence["image_digest"] == workload["image_digest"], "promotion region or digest mismatch")
    checked = datetime.fromisoformat(evidence["checked_at"])
    original_validation = datetime.fromisoformat(intent["validation"]["checked_at"])
    renewal = evidence.get("revalidation")
    if renewal is None:
        verify(original_validation <= checked < datetime.fromisoformat(intent["valid_until"]),
               "promotion evidence is outside the validated window")
    else:
        verify(renewal["snapshot_id"] != intent["snapshot_id"] and renewal["plan_id"] != intent["plan_id"]
               and original_validation < datetime.fromisoformat(renewal["checked_at"])
               <= checked < datetime.fromisoformat(renewal["valid_until"])
               and evidence["approved_revision"] != intent["base_revision"],
               "promotion evidence does not bind a fresh revalidation")


def validator_for(schema_dir, name):
    return Draft202012Validator(load(schema_dir / f"{name}.v1.json"),
                                 format_checker=Draft202012Validator.FORMAT_CHECKER)


def check(root, schema_dir=ROOT / "schemas"):
    documents = {area: [] for area in AREAS}
    for area, (schema, depth) in AREAS.items():
        directory = root / area
        verify(not directory.is_symlink(), f"{area}: symlink refused")
        validator = validator_for(schema_dir, schema)
        for path in sorted(directory.rglob("*")):
            verify(not path.is_symlink(), f"{path.relative_to(root)}: symlink refused")
            if not path.is_file() or path.name == ".gitkeep":
                continue
            relative = path.relative_to(directory)
            verify(path.suffix == ".json" and len(relative.parts) == depth, f"{area}/{relative}: invalid artifact path")
            try:
                payload = load(path)
                validator.validate(payload)
            except (ValidationError, ValueError) as exc:
                location = getattr(exc, "json_path", "document")
                raise ValueError(f"{area}/{relative}: invalid contract at {location}") from exc
            documents[area].append((path, payload))

    intents = {}
    for path, intent in documents["intents"]:
        verify_intent(path, intent)
        intents[intent["plan_id"]] = intent
    for path, promotion in documents["promoted"]:
        verify_promoted(path, promotion, intents)
    for path, calibration in documents["calibration"]:
        verify(path.stem == calibration["calibration_id"], "calibration ID mismatch")
        require_workload(calibration["workload"])
    return {area: len(items) for area, items in documents.items()}


def calibration_values(calibration):
    validator_for(ROOT / "schemas", "calibration-values").validate(calibration)
    workload = calibration["workload"]
    require_workload(workload)
    return {
        "service": workload["service_id"], "site": workload["aws_region"], "deploymentMode": "calibration",
        "clusterId": workload["cluster_id"], "awsRegion": workload["aws_region"],
        "calibrationId": calibration["calibration_id"], "replicaCount": workload["replicas"],
        "containerPort": workload["container_port"], "nodeSelector": workload["worker_selector"],
        "image": {"repository": workload["image_repository"], "digest": workload["image_digest"]},
        "resources": {
            "requests": {"cpu": f'{workload["cpu_mcpu"]}m', "memory": f'{workload["memory_mib"]}Mi'},
            "limits": {"cpu": f'{workload["cpu_limit_mcpu"]}m', "memory": f'{workload["memory_limit_mib"]}Mi'},
        },
        "probes": {"readinessPath": workload["readiness_path"], "livenessPath": workload["liveness_path"]},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--calibration-values", type=Path, help="print validated Helm values for an explicit calibration")
    args = parser.parse_args()
    try:
        if args.calibration_values:
            print(json.dumps(calibration_values(load(args.calibration_values)), sort_keys=True))
        else:
            print(json.dumps(check(args.root), sort_keys=True))
    except ValidationError as exc:
        parser.exit(1, f"Calibration contract rejected at {exc.json_path}\n")
    except (ValueError, OSError) as exc:
        parser.exit(1, f"GitOps contract rejected: {exc}\n")

