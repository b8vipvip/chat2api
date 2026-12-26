"""Image preparation evidence for the host updater; no container mutation."""
from __future__ import annotations

import json
import re
import subprocess
import sys

DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
SERVICES = {"chat2api", "video-renderer"}
SOURCES = {"ghcr-verified", "local-build-cache", "local-build-no-cache",
           "local-build-renderer-mirror-cache", "local-build-renderer-mirror-no-cache"}


def image_id(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("invalid image ID")
    return value


def release_reference(service, value):
    suffix = "" if service == "chat2api" else "-video-renderer"
    prefix = "ghcr.io/b8vipvip/chat2api" + suffix + "@"
    if not isinstance(value, str) or not value.startswith(prefix) or not DIGEST.fullmatch(value[len(prefix):]):
        raise ValueError("invalid immutable release reference")
    return value


def service_keys(mapping, *, release=False):
    if (not isinstance(mapping, dict) or "chat2api" not in mapping or
            not set(mapping) <= SERVICES or (release and set(mapping) != SERVICES)):
        raise ValueError("invalid prepared service set")
    return sorted(mapping)


def compose_targets(config, *, release=False):
    services = config["services"]
    if not isinstance(services, dict):
        raise ValueError("invalid Compose services")
    if release and set(services) != SERVICES:
        raise ValueError("release images do not cover Compose services")
    selected = {name: service for name, service in services.items() if name in SERVICES}
    result = {}
    for name in service_keys(selected, release=release):
        if not isinstance(selected[name], dict):
            raise ValueError("invalid Compose service definition")
        target = selected[name].get("image") or f'{config["name"]}-{name}'
        if (not isinstance(target, str) or not target or target.startswith("-")
                or any(c.isspace() for c in target) or (release and "@" in target)):
            raise ValueError("invalid Compose image target")
        result[name] = target
    if len(set(result.values())) != len(result):
        raise ValueError("Compose image targets are ambiguous")
    return result


def inspect_alias(target, run=subprocess.run):
    result = run(["docker", "image", "inspect", "--format", "{{.Id}}", target],
                 check=True, timeout=30, capture_output=True, text=True)
    return image_id(result.stdout.strip())


def tag_release_images(verified, config, run=subprocess.run):
    """Plan all targets before tagging, and return proof only after all tags succeed."""
    targets = compose_targets(config, release=True)
    proof = {}
    for name in service_keys(verified, release=True):
        item = verified[name]
        proof[name] = {"id": image_id(item["id"]), "reference": release_reference(name, item["reference"]),
                       "target": targets[name]}
    for item in proof.values():
        run(["docker", "tag", item["id"], item["target"]], check=True, timeout=30)
    return proof


def capture_local_images(config, run=subprocess.run):
    return {name: {"target": target, "id": inspect_alias(target, run=run)}
            for name, target in compose_targets(config).items()}


def verify_aliases(proof, run=subprocess.run):
    for name in service_keys(proof):
        if inspect_alias(proof[name]["target"], run=run) != image_id(proof[name]["id"]):
            raise ValueError(f"prepared image alias changed: {name}")


def capture_live_images(api, renderer, run=subprocess.run):
    result = {}
    for name, cid in (("chat2api", api), ("video-renderer", renderer)):
        if not cid and name == "video-renderer":
            continue
        if not CONTAINER_ID.fullmatch(cid):
            raise ValueError("invalid or ambiguous live container ID")
        item = run(["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", cid],
                   check=True, timeout=30, capture_output=True, text=True)
        fields = item.stdout.split()
        if len(fields) != 2 or fields[1] != "true":
            raise ValueError(f"container not running: {name}")
        result[name] = image_id(fields[0])
    return result


def verified_receipt(source, proof, live):
    if source not in SOURCES:
        raise ValueError("unknown image preparation source")
    release = source == "ghcr-verified"
    keys = service_keys(proof, release=release)
    expected = {name: image_id(proof[name]["id"]) for name in keys}
    if live != expected:
        raise ValueError("live container image IDs do not match prepared image IDs")
    images = {name: {"id": expected[name]} for name in keys}
    if release:
        for name in keys:
            images[name]["reference"] = release_reference(name, proof[name]["reference"])
    return {"source": source, "images": images}


def retain_receipt(old, sha, live):
    """Same-SHA no-op retains provenance only if the live image IDs still match."""
    if not isinstance(old, dict) or old.get("commit") != sha:
        return None
    old_receipt = old.get("image_preparation")
    if not isinstance(old_receipt, dict):
        return None
    try:
        return verified_receipt(old_receipt["source"], old_receipt["images"], live)
    except (KeyError, TypeError, ValueError):
        return None


def main():
    op, *args = sys.argv[1:]
    try:
        if op == "tag-release":
            payload = tag_release_images(*map(json.loads, args))
        elif op == "capture-local":
            payload = capture_local_images(json.loads(args[0]))
        elif op == "verify-aliases":
            verify_aliases(json.loads(args[0]))
            payload = {}
        elif op == "live":
            payload = capture_live_images(*args)
        elif op == "receipt":
            payload = verified_receipt(args[0], json.loads(args[1]), json.loads(args[2]))
        elif op == "retain":
            import os
            from pathlib import Path
            sys.path.insert(0, str(Path(os.environ.get("APP_DIR", "/opt/chat2api")) / "scripts"))
            from chat2api_update_storage import read_json
            payload = retain_receipt(read_json(Path(args[0])), args[1], json.loads(args[2]))
        else:
            raise ValueError("unknown image receipt operation")
        print(json.dumps(payload))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        # Do not print Compose config or private image names/CLI arguments.
        if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
            print(f"image preparation proof rejected: {exc}", file=sys.stderr)
        else:
            print(f"image preparation proof rejected: {type(exc).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
