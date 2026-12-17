"""Offline regional inventory, network topology and worker-drain checks."""
import importlib.util
from ipaddress import ip_network
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "infra"
MULTI = ROOT / "multi-region"


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


inv = module("regional_inventory", MULTI / "scripts/inventory.py")
drainer = module("drain_worker", ROOT / "ansible/files/drain_worker.py")
REGIONS = json.loads((MULTI / "regions.json").read_text())
SG = "ap-southeast-1"
EXTRA = "singapore-worker-02"
EXTRA_ID = "i-0123456789abcdef0"
PROVIDER = f"aws:///{SG}a/{EXTRA_ID}"


def inventory_fixture():
    outputs, controls = [], {}
    for index, (region, config) in enumerate(REGIONS.items(), 1):
        cluster = config["cluster"]
        network = ip_network(config["subnet"])
        record = {"schema_version": 1, "cluster_id": cluster, "aws_region": region, "architecture": "amd64",
                  "pod_cidr": config["pods"], "service_cidr": config["services"], "worker_type": "t3.medium",
                  "worker_floor": 1, "worker_selector": {"platform.nt548/pool": cluster}, "nodes": {}}
        for host_id, role in enumerate(("server", "worker"), 10):
            record["nodes"][f"{cluster}-{role}-01"] = {
                "instance_id": f"i-{index * 100 + host_id:017x}", "private_ip": str(network[host_id]),
                "availability_zone": region + "a", "role": role, "protected": True,
                "instance_type": config[f"{role}_type"],
            }
        outputs.append({"regional_inventory": {"value": record}})
        controls[region] = {"transfer_bucket": f"offline-fixture-{cluster}",
                            "join_secret_arn": f"arn:aws:secretsmanager:{region}:000000000000:secret:offline-fixture",
                            "k3s_version": "v1.33.9+k3s1", "installer_sha256": "a" * 64}
    return outputs, controls


class InventoryTests(unittest.TestCase):
    def test_inventory_ssm_identity_and_isolation(self):
        outputs, controls = inventory_fixture()
        result = inv.inventory(outputs, controls, REGIONS)["all"]
        self.assertEqual(len(result["hosts"]), 6)
        for key, host in result["hosts"].items():
            cluster = host["cluster_id"]
            self.assertEqual(host["ansible_aws_ssm_region"], host["aws_region"])
            self.assertEqual(host["ansible_aws_ssm_instance_id"], host["instance_id"])
            self.assertEqual(host["provider_id"], f'aws:///{host["az"]}/{host["instance_id"]}')
            self.assertEqual(result["hosts"][host["cluster_server"]]["private_ip"], host["server_ip"])
            self.assertIn(key, result["children"][cluster]["hosts"])
        serialized = json.dumps(result)
        self.assertNotIn("kubeconfig", serialized)
        self.assertNotIn("public_ip", serialized)
        self.assertNotIn("join_token", serialized)

    def test_ambiguous_instance_and_wrong_region_are_rejected(self):
        outputs, controls = inventory_fixture()
        wrong = outputs[1]["regional_inventory"]["value"]
        wrong["nodes"]["mumbai-worker-01"]["instance_id"] = (
            outputs[0]["regional_inventory"]["value"]["nodes"]["singapore-worker-01"]["instance_id"]
        )
        with self.assertRaisesRegex(ValueError, "EC2 identity"):
            inv.inventory(outputs, controls, REGIONS)
        outputs, controls = inventory_fixture()
        outputs[2]["regional_inventory"]["value"]["nodes"]["tokyo-worker-01"]["availability_zone"] = "ap-south-1a"
        with self.assertRaisesRegex(ValueError, "EC2 identity"):
            inv.inventory(outputs, controls, REGIONS)

    def test_three_state_keys_and_non_overlapping_networks(self):
        networks = []
        keys = set()
        for region, config in REGIONS.items():
            cluster_dir = MULTI / "roots" / config["cluster"]
            root = (cluster_dir / "main.tf").read_text()
            bucket = (cluster_dir / "backend.hcl.example").read_text()
            key = re.search(r'key\s*= "(.*?)"', root).group(1)
            self.assertEqual(key, f"mvp/{region}/cluster.tfstate")
            self.assertIn(config["cluster"], bucket)
            self.assertRegex(root, r"use_lockfile\s*= true")
            self.assertRegex(root, r"encrypt\s*= true")
            keys.add(key)
            self.assertTrue(ip_network(config["subnet"]).subnet_of(ip_network(config["vpc"])))
            for kind in ("vpc", "pods", "services"):
                network = ip_network(config[kind])
                self.assertTrue(all(not network.overlaps(prior) for prior in networks))
                networks.append(network)
        self.assertEqual(len(keys), 3)
        self.assertIn("mvp/global/peering.tfstate", (MULTI / "roots/peering/main.tf").read_text())


class DrainTests(unittest.TestCase):
    def kube(self, *, surviving=True, pods=False):
        self.calls = []
        def command(*args):
            self.calls.append(args)
            if args[:2] == ("get", "node"):
                return json.dumps({"metadata": {"uid": "fixture-uid", "labels": {
                    "platform.nt548/pool": "singapore", "platform.nt548/cluster-id": "singapore",
                }}, "spec": {"providerID": PROVIDER,
                             "unschedulable": any(call[0] == "cordon" for call in self.calls)}})
            if args[:2] == ("get", "nodes"):
                return json.dumps({"items": [{"metadata": {"name": "singapore-worker-01"}, "spec": {},
                                              "status": {"conditions": [{"type": "Ready", "status": "True"}]}}]
                                  if surviving else []})
            if args[:2] == ("get", "pods"):
                return json.dumps({"items": [{"status": {"phase": "Running"}, "metadata": {}}] if pods else []})
            return ""
        return command

    def run_drain(self, kube, key=EXTRA, uid="fixture-uid"):
        return drainer.drain(kube, "singapore", key, EXTRA_ID, PROVIDER, uid, "a" * 64, "b" * 64)

    def test_eviction_honors_pdb_and_emits_exact_receipt(self):
        proof = self.run_drain(self.kube())
        eviction = next(call for call in self.calls if call[0] == "drain")
        self.assertEqual(eviction, ("drain", EXTRA, "--ignore-daemonsets", "--timeout=300s"))
        self.assertEqual(proof["status"], "DRAIN_VERIFIED")
        self.assertEqual(proof["instance_id"], EXTRA_ID)
        self.assertEqual(proof["node_uid"], "fixture-uid")

    def test_wrong_identity_last_worker_no_survivor_and_blocking_pods(self):
        for kube, key, uid, message in (
            (self.kube(), "singapore-worker-01", "fixture-uid", "protected"),
            (self.kube(), EXTRA, "other-uid", "identity"),
            (self.kube(surviving=False), EXTRA, "fixture-uid", "schedulable worker"),
            (self.kube(pods=True), EXTRA, "fixture-uid", "blocking Pods"),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.run_drain(kube, key=key, uid=uid)

    def test_eviction_failure_cannot_emit_receipt(self):
        mocked = self.kube()
        def kube(*args):
            if args[0] == "drain":
                raise subprocess.CalledProcessError(1, args)
            return mocked(*args)
        with self.assertRaises(subprocess.CalledProcessError):
            self.run_drain(kube)


class TokenTests(unittest.TestCase):
    def test_local_token_file_is_pinned_private_and_idempotent(self):
        fake_password = "fixture_password_" + "x" * 32
        client = SimpleNamespace(get_secret_value=lambda **kwargs: {"SecretString": fake_password})
        sdk = SimpleNamespace(client=lambda *args, **kwargs: client)
        with patch.dict(sys.modules, {"boto3": sdk}):
            token = module("regional_token", ROOT / "ansible/roles/common/files/regional_token.py")
        with TemporaryDirectory() as tmp:
            target = Path(tmp) / "only-local"
            self.assertTrue(token.update("fixture-secret", SG, target, "a" * 64))
            self.assertEqual(target.read_text(), f"K10{'a' * 64}::agent:{fake_password}\n")
            if sys.platform != "win32":
                self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                self.assertFalse(token.update("fixture-secret", SG, target, "a" * 64))
            with self.assertRaises(ValueError):
                token.render(fake_password, "wrong-ca")


if __name__ == "__main__":
    if sys.argv[1:] == ["--inventory-fixture"]:
        print(json.dumps(inv.inventory(*inventory_fixture(), REGIONS)))
    else:
        unittest.main()

