"""Render the monitoring configuration for the three approved regions."""
import json
from pathlib import Path
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "platform/multi-region/chart"
DIGEST = "sha256:" + "a" * 64
TARGETS = {"singapore": ("ap-southeast-1", "10.64.16.10"), "mumbai": ("ap-south-1", "10.64.32.10"),
           "tokyo": ("ap-northeast-1", "10.64.48.10")}


def render(cluster, *, public=False, grafana=False):
    cmd = ["helm", "template", "monitor", str(CHART), "--namespace", "monitoring"]
    values = {"cluster": cluster, "awsRegion": TARGETS[cluster][0],
              "blackboxImage": "offline.invalid/blackbox@" + DIGEST, "proxyImage": "offline.invalid/proxy@" + DIGEST,
              "grafanaImage": "offline.invalid/grafana@" + DIGEST, "grafanaEnabled": str(grafana).lower(),
              "workloadNamespaces[0]": "demo-work", "regionalTargets[0]": "https://sample.example.invalid/healthz"}
    for key, (_, address) in TARGETS.items():
        values[f"metricsTargets.{key}"] = f"https://{address if not public else '8.8.8.8'}:9443"
    for name, value in values.items():
        cmd.extend(("--set", f"{name}={value}"))
    result = subprocess.run(cmd, check=True, text=True, capture_output=True, timeout=20)
    return {item["metadata"]["name"] + ":" + item["kind"]: item
            for item in yaml.safe_load_all(result.stdout) if item}


class MonitoringTests(unittest.TestCase):
    def test_three_clusters_and_private_authenticated_gateway(self):
        for cluster in TARGETS:
            with self.subTest(cluster):
                items = render(cluster, grafana=cluster == "singapore")
                self.assertEqual(items["nt548-regional-https:Probe"]["spec"]["targets"]["staticConfig"]["labels"]
                                 ["origin_aws_region"], TARGETS[cluster][0])
                self.assertEqual(items["nt548-workloads:PodMonitor"]["spec"]["namespaceSelector"]["matchNames"],
                                 ["demo-work"])
                config = items["nt548-metrics-gateway:ConfigMap"]["data"]["default.conf"]
                self.assertIn("auth_basic", config)
                self.assertIn("listen 9443 ssl", config)
                self.assertNotIn("Ingress", [item["kind"] for item in items.values()])
                if cluster == "singapore":
                    data = items["nt548-grafana:ConfigMap"]["data"]
                    self.assertEqual(len(yaml.safe_load(data["datasources.yaml"])["datasources"]), 3)
                    self.assertGreaterEqual(len(json.loads(data["platform.json"])["panels"]), 8)
                else:
                    self.assertNotIn("nt548-grafana:Deployment", items)

    def test_public_datasource_or_remote_grafana_refused(self):
        with self.assertRaises(subprocess.CalledProcessError):
            render("singapore", public=True, grafana=True)
        with self.assertRaises(subprocess.CalledProcessError):
            render("tokyo", grafana=True)


if __name__ == "__main__":
    unittest.main()

