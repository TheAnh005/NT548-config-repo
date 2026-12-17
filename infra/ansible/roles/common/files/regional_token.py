#!/usr/bin/python3
"""Render a k3s token file on the target EC2 host using its scoped instance role."""
import argparse
from pathlib import Path
import os
import re
import tempfile

import boto3


def render(password, ca_hash=None):
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", password):
        raise ValueError("invalid agent credential format")
    if ca_hash:
        if not re.fullmatch(r"[a-f0-9]{64}", ca_hash):
            raise ValueError("invalid server CA hash")
        return f"K10{ca_hash}::agent:{password}\n"
    return password + "\n"


def update(secret_id, region, path, ca_hash=None):
    secret = boto3.client("secretsmanager", region_name=region).get_secret_value(SecretId=secret_id)["SecretString"]
    desired = render(secret, ca_hash)
    if path.is_file() and path.read_text() == desired and path.stat().st_mode & 0o777 == 0o600:
        return False
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(desired)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("secret_arn")
    parser.add_argument("region")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--ca-hash")
    args = parser.parse_args()
    try:
        print("changed" if update(args.secret_arn, args.region, args.destination, args.ca_hash) else "unchanged")
    except Exception:
        parser.exit(1, "Unable to materialize the regional join credential\n")

