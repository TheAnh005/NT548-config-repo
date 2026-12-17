"""Generate an SSM Ansible inventory from regional Terraform output artifacts."""
import argparse
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def inventory(outputs, settings, regions):
    hostvars = {}
    groups = {"regional_servers": [], "regional_workers": []}
    seen_regions, instances = set(), set()
    for payload in outputs:
        record = payload.get("regional_inventory", payload)
        if "value" in record:
            record = record["value"]
        region, cluster = record["aws_region"], record["cluster_id"]
        configured = regions[region]
        controls = settings[region]
        if (region in seen_regions or cluster != configured["cluster"] or record["schema_version"] != 1
                or record["architecture"] != "amd64" or record["pod_cidr"] != configured["pods"]
                or record["service_cidr"] != configured["services"] or record["worker_type"] != configured["worker_type"]
                or record["worker_selector"] != {"platform.nt548/pool": cluster} or record["worker_floor"] != 1):
            raise ValueError("regional identity or worker pool mismatch")
        seen_regions.add(region)
        server_key = f"{cluster}-server-01"
        base_worker = configured["base_worker"]
        hosts = record["nodes"]
        if hosts[server_key]["role"] != "server" or hosts[base_worker]["role"] != "worker":
            raise ValueError("missing fixed server or baseline worker")
        transfer_bucket = controls["transfer_bucket"]
        secret_arn = controls["join_secret_arn"]
        if (not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", transfer_bucket)
                or not re.fullmatch(rf"arn:aws:secretsmanager:{region}:\d{{12}}:secret:[a-zA-Z0-9/_+=.@-]+", secret_arn)):
            raise ValueError("invalid regional SSM or Secrets Manager references")
        if (not re.fullmatch(r"v1\.\d+\.\d+\+k3s\d+", controls["k3s_version"])
                or not re.fullmatch(r"[a-f0-9]{64}", controls["installer_sha256"])):
            raise ValueError("an approved k3s version and installer digest are required")
        groups[cluster] = sorted(hosts)
        addresses = set()
        for key, node in sorted(hosts.items()):
            expected_role = "server" if key == server_key else "worker"
            expected_type = configured["server_type"] if expected_role == "server" else configured["worker_type"]
            address = ip_address(node["private_ip"])
            instance = node["instance_id"]
            if (key in hostvars or instance in instances or not re.fullmatch(r"i-(?:[0-9a-f]{8}|[0-9a-f]{17})", instance)
                    or (key != server_key and not re.fullmatch(rf"{cluster}-worker-(0[1-9]|[12][0-9]|3[0-2])", key))
                    or node["role"] != expected_role or node["instance_type"] != expected_type
                    or node["protected"] is not (key in {server_key, base_worker})
                    or not re.fullmatch(rf"{region}[a-z]", node["availability_zone"])
                    or address not in ip_network(configured["subnet"]) or address in addresses):
                raise ValueError("unexpected EC2 identity, node role or address")
            addresses.add(address)
            instances.add(instance)
            groups["regional_servers" if expected_role == "server" else "regional_workers"].append(key)
            hostvars[key] = {
                "ansible_connection": "amazon.aws.aws_ssm", "ansible_aws_ssm_instance_id": instance,
                "ansible_aws_ssm_region": region, "ansible_aws_ssm_bucket_name": transfer_bucket,
                "ansible_aws_ssm_bucket_sse_mode": "AES256", "ansible_become": True,
                "cluster_id": cluster, "aws_region": region, "node_key": key, "k3s_role": expected_role,
                "instance_id": instance, "instance_type": expected_type,
                "private_ip": str(address), "az": node["availability_zone"],
                "protected_worker": node["protected"], "cluster_server": server_key,
                "server_ip": hosts[server_key]["private_ip"], "pod_cidr": record["pod_cidr"],
                "service_cidr": record["service_cidr"], "join_secret_arn": secret_arn,
                "k3s_version": controls["k3s_version"], "installer_sha256": controls["installer_sha256"],
                "provider_id": f'aws:///{node["availability_zone"]}/{instance}',
            }
    # JSON is also valid YAML for Ansible's static inventory plugin.
    return {"all": {
        "hosts": hostvars,
        "children": {
            group: {"hosts": {host: {} for host in members}}
            for group, members in groups.items()
        },
    }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", required=True, type=Path)
    parser.add_argument("outputs", nargs="+", type=Path)
    args = parser.parse_args()
    try:
        settings = json.loads(args.settings.read_text())
        regions = json.loads((ROOT / "regions.json").read_text())
        print(json.dumps(inventory([json.loads(path.read_text()) for path in args.outputs], settings, regions)))
    except (OSError, KeyError, ValueError, TypeError):
        parser.exit(2, "Invalid regional Terraform output or SSM settings\n")


if __name__ == "__main__":
    main()

