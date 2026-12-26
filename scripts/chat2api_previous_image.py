#!/usr/bin/env python3
"""Pin a previous image, or reconstruct it offline from a running container rootfs."""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

DOCKERFILES = {
    "chat2api": "Dockerfile",
    "video-renderer": "Dockerfile.video-renderer",
}
BACKUP_REFERENCES = {
    "chat2api": "chat2api-rollback-api:previous",
    "video-renderer": "chat2api-rollback-renderer:previous",
}
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")
CONTAINER_ID = re.compile(r"^[0-9a-f]{12,64}$")
VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
RUNTIME_SHA = re.compile(r"[0-9a-f]{40}")
# Use the same stamp-over-baked identity semantics as the application, but
# reject aliases/non-regular files and bound reads. Never infer an effective
# runtime commit from an OCI label (a hotfix keeps the old image labels).
RUNTIME_PROOF_CODE = r'''
import json, os, re, stat
path = "/app/.gptauto-runtime-sha"
def signature(item):
    return (item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns,
            item.st_ctime_ns, item.st_nlink)
try:
    initial = os.lstat(path)
except FileNotFoundError:
    if os.path.lexists(path):
        raise SystemExit("runtime stamp appeared during inspection")
    sha = os.environ.get("CHAT2API_BUILD_COMMIT", "").strip()
    source = "baked"
else:
    if (not stat.S_ISREG(initial.st_mode) or initial.st_nlink != 1
            or not 1 <= initial.st_size <= 128):
        raise SystemExit("runtime stamp is not a bounded single-link regular file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode)
                or signature(initial) != signature(before)):
            raise SystemExit("runtime stamp changed before read")
        raw = os.read(fd, 129)
        after = os.fstat(fd)
        named = os.stat(path, follow_symlinks=False)
        if (not stat.S_ISREG(named.st_mode)
                or signature(before) != signature(after)
                or signature(after) != signature(named)
                or len(raw) != before.st_size):
            raise SystemExit("runtime stamp changed during read")
        sha = raw.decode("ascii").strip()
        source = "stamp"
    finally:
        os.close(fd)
if not re.fullmatch(r"[0-9a-f]{40}", sha):
    raise SystemExit("runtime commit unavailable")
print(json.dumps({"sha": sha, "source": source}, separators=(",", ":")))
'''


class ImageRecoveryError(RuntimeError):
    pass


def _run(
    args: list[str], *, run: Callable[..., Any], timeout: int = 30
) -> Any:
    try:
        result = run(
            args, capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageRecoveryError("Docker/Git command could not complete") from exc
    if getattr(result, "returncode", 1) != 0:
        detail = str(getattr(result, "stderr", "") or "").strip()
        raise ImageRecoveryError(detail[:500] or "Docker/Git command failed")
    return result


def _inspect_image(image_ref: str, *, run: Callable[..., Any]) -> str:
    try:
        result = run(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image_ref],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ImageRecoveryError("Docker image inspection failed") from exc
    if getattr(result, "returncode", 1) != 0:
        return ""
    return str(getattr(result, "stdout", "") or "").strip()


def _parse_runtime_proof(result: Any) -> tuple[str, str]:
    try:
        record = json.loads(str(result.stdout or ""))
    except (ValueError, TypeError) as exc:
        raise ImageRecoveryError("API runtime proof is invalid") from exc
    if not isinstance(record, dict) or set(record) != {"sha", "source"}:
        raise ImageRecoveryError("API runtime proof is invalid")
    sha, source = record["sha"], record["source"]
    if not isinstance(sha, str) or not RUNTIME_SHA.fullmatch(sha) or source not in ("stamp", "baked"):
        raise ImageRecoveryError("API runtime proof is invalid")
    return sha, source


def _require_running_container(
    container_id: str, image_id: str, *, run: Callable[..., Any]
) -> None:
    if not CONTAINER_ID.fullmatch(container_id):
        raise ImageRecoveryError("running container ID is invalid")
    inspect = _run(
        ["docker", "inspect", "--format", "{{.Image}} {{.State.Running}}", container_id],
        run=run,
    )
    fields = str(inspect.stdout or "").strip().split()
    if len(fields) != 2 or fields[0] != image_id or fields[1].lower() != "true":
        raise ImageRecoveryError("running container identity changed before rootfs export")


def _running_api_proof(
    container_id: str, image_id: str, *, run: Callable[..., Any]
) -> tuple[str, str]:
    _require_running_container(container_id, image_id, run=run)
    proof = _parse_runtime_proof(_run(
        ["docker", "exec", container_id, "python", "-I", "-c", RUNTIME_PROOF_CODE],
        run=run,
    ))
    _require_running_container(container_id, image_id, run=run)
    return proof


def _image_api_proof(image_id: str, *, run: Callable[..., Any]) -> tuple[str, str]:
    if not SHA256.fullmatch(image_id):
        raise ImageRecoveryError("API proof requires an immutable image ID")
    return _parse_runtime_proof(_run(
        [
            "docker", "run", "--rm", "--pull", "never", "--network", "none",
            "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--entrypoint", "python", image_id, "-I", "-c", RUNTIME_PROOF_CODE,
        ],
        run=run, timeout=60,
    ))


def _logical_dockerfile_lines(source: str) -> list[str]:
    lines: list[str] = []
    pending = ""
    for raw in source.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if pending:
            pending += " " + line
        else:
            pending = line
        if pending.endswith("\\"):
            pending = pending[:-1].rstrip()
            continue
        lines.append(pending)
        pending = ""
    if pending:
        lines.append(pending)
    return lines


def _expand_build_args(value: str, build_args: dict[str, str]) -> str:
    return VARIABLE.sub(lambda match: build_args.get(match.group(1), match.group(0)), value)


def parse_dockerfile_config(
    source: str, *, build_args: dict[str, str]
) -> dict[str, Any]:
    """Read the runtime metadata directives from the exact old Dockerfile."""
    config: dict[str, Any] = {
        "Env": [],
        "Labels": {},
        "ExposedPorts": {},
        "Volumes": {},
    }
    for line in _logical_dockerfile_lines(source):
        instruction, _, value = line.partition(" ")
        instruction = instruction.upper()
        value = value.strip()
        if not value:
            continue
        if instruction == "ENV":
            tokens = shlex.split(value)
            if len(tokens) >= 2 and "=" not in tokens[0]:
                tokens = [tokens[0] + "=" + " ".join(tokens[1:])]
            for token in tokens:
                if "=" in token:
                    key, env_value = token.split("=", 1)
                    config["Env"].append(
                        key + "=" + _expand_build_args(env_value, build_args)
                    )
        elif instruction == "LABEL":
            for token in shlex.split(value):
                if "=" in token:
                    key, label_value = token.split("=", 1)
                    config["Labels"][key] = _expand_build_args(label_value, build_args)
        elif instruction == "WORKDIR":
            config["WorkingDir"] = _expand_build_args(value, build_args)
        elif instruction == "USER":
            config["User"] = _expand_build_args(value, build_args)
        elif instruction == "EXPOSE":
            for port in shlex.split(value):
                config["ExposedPorts"][port] = {}
        elif instruction == "VOLUME":
            volumes = json.loads(value) if value.startswith("[") else shlex.split(value)
            config["Volumes"].update({item: {} for item in volumes})
        elif instruction in ("CMD", "ENTRYPOINT"):
            if value.startswith("["):
                parsed = json.loads(value)
            else:
                parsed = ["/bin/sh", "-c", value]
            config["Cmd" if instruction == "CMD" else "Entrypoint"] = parsed
        elif instruction == "STOPSIGNAL":
            config["StopSignal"] = value
        elif instruction == "HEALTHCHECK":
            if value.upper() == "NONE":
                config["Healthcheck"] = {"Test": ["NONE"]}
            # Current chat2api Dockerfiles do not define a healthcheck. Compose
            # owns the renderer healthcheck and applies it when the container is recreated.
    if not config.get("WorkingDir"):
        raise ImageRecoveryError("previous Dockerfile has no WORKDIR")
    if not config.get("Cmd") and not config.get("Entrypoint"):
        raise ImageRecoveryError("previous Dockerfile has no CMD or ENTRYPOINT")
    return config


def docker_import_changes(image_config: dict[str, Any]) -> list[str]:
    changes: list[str] = []
    for item in image_config.get("Env") or []:
        if isinstance(item, str) and "=" in item:
            key, value = item.split("=", 1)
            changes.append("ENV " + key + "=" + json.dumps(value, ensure_ascii=False))
    if image_config.get("WorkingDir"):
        changes.append("WORKDIR " + image_config["WorkingDir"])
    if image_config.get("User"):
        changes.append("USER " + image_config["User"])
    for port in sorted((image_config.get("ExposedPorts") or {}).keys()):
        changes.append("EXPOSE " + port)
    volumes = sorted((image_config.get("Volumes") or {}).keys())
    if volumes:
        changes.append("VOLUME " + json.dumps(volumes))
    for key, value in sorted((image_config.get("Labels") or {}).items()):
        changes.append("LABEL " + key + "=" + json.dumps(str(value), ensure_ascii=False))
    if image_config.get("Entrypoint") is not None:
        changes.append("ENTRYPOINT " + json.dumps(image_config["Entrypoint"], ensure_ascii=False))
    if image_config.get("Cmd") is not None:
        changes.append("CMD " + json.dumps(image_config["Cmd"], ensure_ascii=False))
    if image_config.get("StopSignal"):
        changes.append("STOPSIGNAL " + image_config["StopSignal"])
    if image_config.get("Healthcheck", {}).get("Test") == ["NONE"]:
        changes.append("HEALTHCHECK NONE")
    return changes


def recover_from_container_export(
    container_id: str,
    *,
    image_id: str,
    backup_ref: str,
    service: str,
    config: dict[str, Any],
    data_dir: str | Path,
    run: Callable[..., Any] = subprocess.run,
    export_timeout: int = 180,
    expected_runtime_proof: tuple[str, str] | None = None,
) -> str:
    _require_running_container(container_id, image_id, run=run)
    if service == "chat2api":
        if expected_runtime_proof is None:
            raise ImageRecoveryError("API rollback requires live runtime proof")
        if _running_api_proof(container_id, image_id, run=run) != expected_runtime_proof:
            raise ImageRecoveryError("live API runtime changed before rootfs export")

    data_path = Path(data_dir)
    data_path.mkdir(parents=True, exist_ok=True)
    fd, tar_path = tempfile.mkstemp(
        prefix=f".chat2api-rollback-{service}-", suffix=".tar", dir=data_path
    )
    os.close(fd)
    temporary_ref = backup_ref.split(":", 1)[0] + ":reconstructed-" + container_id[:12]
    temporary_created = False
    try:
        _run(
            ["docker", "export", "--output", tar_path, container_id],
            run=run,
            timeout=export_timeout,
        )
        # The live container may have been hotfixed again during the export.
        # Never pin a rootfs from an unverified generation.
        if service == "chat2api" and _running_api_proof(
            container_id, image_id, run=run
        ) != expected_runtime_proof:
            raise ImageRecoveryError("live API runtime changed during rootfs export")
        _require_running_container(container_id, image_id, run=run)
        command = ["docker", "import"]
        for change in docker_import_changes(config):
            command.extend(["--change", change])
        command.extend([tar_path, temporary_ref])
        _run(command, run=run, timeout=240)
        temporary_created = True
        backup_id = _inspect_image(temporary_ref, run=run)
        if not SHA256.fullmatch(backup_id):
            raise ImageRecoveryError("reconstructed rollback image ID is invalid")
        if service == "chat2api":
            # Import config recreates the Dockerfile's baked commit. If the live
            # runtime was stamped, require the recovered rootfs's stamp itself,
            # not the newly supplied environment value, to prove the same SHA.
            if _image_api_proof(backup_id, run=run) != expected_runtime_proof:
                raise ImageRecoveryError("reconstructed API runtime proof mismatch")
            _run(
                [
                    "docker", "run", "--rm", "--pull", "never", "--network", "none",
                    "--entrypoint", "sh", backup_id,
                    "-c", "command -v uvicorn >/dev/null && python -c 'import app.entry'",
                ],
                run=run,
                timeout=60,
            )
            if _running_api_proof(container_id, image_id, run=run) != expected_runtime_proof:
                raise ImageRecoveryError("live API runtime changed before rollback tag")
        else:
            _run(
                [
                    "docker", "run", "--rm", "--network", "none",
                    "--entrypoint", "sh", temporary_ref,
                    "-c", "command -v python3 >/dev/null && test -x /opt/chat2api-video-renderer/worker.py",
                ],
                run=run,
                timeout=60,
            )
        _run(["docker", "tag", backup_id, backup_ref], run=run)
        if _inspect_image(backup_ref, run=run) != backup_id:
            raise ImageRecoveryError("final rollback tag does not preserve the reconstructed image ID")
        return backup_id
    except Exception:
        if temporary_created:
            try:
                run(
                    ["docker", "image", "rm", temporary_ref],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            except Exception:
                pass
        raise
    finally:
        if temporary_created:
            try:
                run(
                    ["docker", "image", "rm", temporary_ref],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            except Exception:
                pass
        try:
            os.unlink(tar_path)
        except OSError:
            pass


def ensure_image_available(
    image_id: str,
    *,
    service: str,
    release_version: str,
    from_commit: str,
    container_id: str,
    backup_ref: str,
    repo_dir: str | Path,
    data_dir: str | Path,
    run: Callable[..., Any] = subprocess.run,
    export_timeout: int = 180,
) -> dict[str, str]:
    if not isinstance(image_id, str) or not SHA256.fullmatch(image_id):
        raise ImageRecoveryError("running container image ID is invalid")
    if service not in DOCKERFILES or backup_ref != BACKUP_REFERENCES[service]:
        raise ImageRecoveryError("previous image service or backup reference is invalid")
    if not VERSION.fullmatch(release_version):
        raise ImageRecoveryError("previous runtime release version is invalid")
    if not re.fullmatch(r"[0-9a-f]{40}", from_commit):
        raise ImageRecoveryError("previous source commit is invalid")

    live_proof = None
    if service == "chat2api":
        live_proof = _running_api_proof(container_id, image_id, run=run)
        if live_proof[0] != from_commit:
            raise ImageRecoveryError("live API runtime does not match intended rollback commit")

    local_id = _inspect_image(image_id, run=run)
    if local_id:
        if local_id != image_id:
            raise ImageRecoveryError("local image ID does not match running container")
        reusable = True
        if service == "chat2api":
            try:
                reusable = _image_api_proof(image_id, run=run) == live_proof
            except ImageRecoveryError:
                reusable = False
        if reusable:
            if service == "chat2api" and _running_api_proof(
                container_id, image_id, run=run
            ) != live_proof:
                raise ImageRecoveryError("live API runtime changed before local rollback tag")
            _run(["docker", "tag", image_id, backup_ref], run=run)
            if _inspect_image(backup_ref, run=run) != image_id:
                raise ImageRecoveryError("local rollback tag does not preserve the previous image ID")
            return {"backup_image_id": image_id, "source": "local"}

    dockerfile = DOCKERFILES[service]
    source = _run(
        ["git", "-C", str(repo_dir), "show", f"{from_commit}:{dockerfile}"],
        run=run,
        timeout=30,
    )
    build_args = {
        "CHAT2API_BUILD_COMMIT": from_commit,
        "CHAT2API_RELEASE_VERSION": release_version,
    }
    config = parse_dockerfile_config(str(source.stdout or ""), build_args=build_args)
    backup_id = recover_from_container_export(
        container_id,
        image_id=image_id,
        backup_ref=backup_ref,
        service=service,
        config=config,
        data_dir=data_dir,
        run=run,
        export_timeout=export_timeout,
        expected_runtime_proof=live_proof,
    )
    return {"backup_image_id": backup_id, "source": "container-export"}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--service", choices=tuple(DOCKERFILES), required=True)
    parser.add_argument("--release-version", required=True)
    parser.add_argument("--from-commit", required=True)
    parser.add_argument("--container-id", required=True)
    parser.add_argument("--backup-ref", required=True)
    parser.add_argument("--repo-dir", required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--export-timeout", type=int, default=180)
    args = parser.parse_args()
    try:
        result = ensure_image_available(
            args.image_id,
            service=args.service,
            release_version=args.release_version,
            from_commit=args.from_commit,
            container_id=args.container_id,
            backup_ref=args.backup_ref,
            repo_dir=args.repo_dir,
            data_dir=args.data_dir,
            export_timeout=args.export_timeout,
        )
    except ImageRecoveryError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result | {"available": True}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
