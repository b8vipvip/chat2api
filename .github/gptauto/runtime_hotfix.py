"""Host-only transactional Docker runtime overlay for an exact verified Git SHA.

Not a workflow scheduler. Invoked exclusively by the already-locked product host
updater after Git fetch, plan classification and explicit administrator action.
"""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import tempfile
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from chat2api_update_storage import read_json, validate_directory, write_json_atomic

try:
    from .smart_update import plan_for_git, _metadata_only
except ImportError:
    from smart_update import plan_for_git, _metadata_only

SHA = re.compile(r"^[0-9a-f]{40}$")
MAP = {
    "chat2api": ("app/", "/app/app/", "CHAT2API_BUILD_COMMIT"),
    "qnbot": ("services/api-control-plane/", "/app/", "CONTROL_PLANE_BUILD_COMMIT"),
}
PROVIDER = {"chat2api": "b8vipvip/chat2api", "qnbot": "b8vipvip/qnbot"}


class HotfixError(RuntimeError):
    def __init__(self, message: str, *, ci_status: str = "",
                 failed_check: str = "", rollback_result: str = "not_required",
                 rollback_succeeded: bool = False):
        super().__init__(message)
        self.ci_status = ci_status
        self.failed_check = failed_check
        self.rollback_result = rollback_result
        self.rollback_succeeded = rollback_succeeded


class UnhealthyBaseline(HotfixError):
    """Only raised by the pre-write health check, after exact-SHA CI."""


def run(*args: str, timeout: int = 30) -> str:
    p = subprocess.run(args, check=True, capture_output=True,
                       text=True, timeout=timeout)
    return p.stdout.strip()


def github_ci_status(repo: str, sha: str,
                    checks: tuple[str, ...]) -> tuple[str, str, str]:
    """Classify required Actions for one exact SHA.

    A completed failure/cancellation is terminal unless a retry of that same
    named workflow is still running. A successful run for the exact SHA passes.
    Missing runs remain pending only while GitHub is creating the push run.
    """
    if not SHA.fullmatch(sha) or repo not in PROVIDER or not checks:
        return "failure", "Invalid repository, target SHA, or required-check list", ""
    url = ("https://api.github.com/repos/" + PROVIDER[repo] +
           "/actions/runs?head_sha=" + sha + "&per_page=100")
    token = os.getenv("GPTAUTO_GITHUB_TOKEN", "").strip()
    headers = {"Accept": "application/vnd.github+json",
               "User-Agent": "GPTAuto-Smart-Update-Host/1"}
    if token:
        headers["Authorization"] = "Bearer " + token
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers),
                                timeout=18) as reply:
        payload = json.load(reply)
    runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
    if not isinstance(runs, list):
        return "unavailable", "GitHub Actions API returned an invalid workflow_runs payload", ""
    pending_checks = []
    failed_checks = []
    for check in checks:
        matching = [
            item for item in runs
            if isinstance(item, dict)
            and item.get("name") == check
            and item.get("head_sha") == sha
            and item.get("event") in {"push", "workflow_dispatch"}
        ]
        if not matching:
            pending_checks.append(check + " (no exact-SHA push run found yet)")
            continue
        latest = max(
            matching,
            key=lambda item: (
                str(item.get("created_at") or ""),
                int(item.get("run_attempt") or 0),
                int(item.get("id") or 0),
            ),
        )
        run_id = latest.get("id")
        run_state = str(latest.get("status") or "unknown")
        conclusion = str(latest.get("conclusion") or "")
        if run_state == "completed":
            if conclusion == "success":
                continue
            terminal = conclusion or "unknown"
            suffix = " (run #" + str(run_id) + ")" if run_id is not None else ""
            failed_checks.append(check + "=" + terminal + suffix)
            continue
        if run_state in {"queued", "in_progress", "waiting", "requested", "pending"}:
            started = str(latest.get("run_started_at") or latest.get("created_at") or "")
            attempt = latest.get("run_attempt")
            run_label = "run #" + str(run_id) if run_id is not None else "run ID unavailable"
            if attempt:
                run_label += " attempt " + str(attempt)
            if started:
                run_label += " started " + started
            pending_checks.append(check + " (" + run_label + ", " + run_state + ")")
            continue
        suffix = " (run #" + str(run_id) + ")" if run_id is not None else ""
        failed_checks.append(check + "=" + run_state + "/" + (conclusion or "unknown") + suffix)
    if failed_checks:
        return ("failure",
                "Required exact-SHA GitHub Actions failed or were cancelled: "
                + "; ".join(failed_checks),
                ", ".join(failed_checks))
    if pending_checks:
        return ("pending",
                "Required exact-SHA GitHub Actions are still pending: "
                + ", ".join(pending_checks),
                "")
    return "success", "All required exact-SHA GitHub Actions succeeded", ""


def github_ci_succeeded(repo: str, sha: str, checks: tuple[str, ...]) -> bool:
    """Compatibility wrapper; only exact-SHA completed successes pass."""
    try:
        return github_ci_status(repo, sha, checks)[0] == "success"
    except (OSError, ValueError, TimeoutError, http.client.HTTPException):
        return False


def wait_for_github_ci_result(repo: str, sha: str, checks: tuple[str, ...],
                              *, max_wait_seconds: int = 900,
                              poll_seconds: int = 20) -> tuple[str, str, str]:
    """Wait only while exact-SHA checks are pending; fail/cancel immediately."""
    if not SHA.fullmatch(sha) or repo not in PROVIDER or not checks:
        return "failure", "Invalid repository, target SHA, or required-check list", ""
    if not 0 <= max_wait_seconds <= 900 or not 1 <= poll_seconds <= 60:
        raise ValueError("Invalid CI wait budget")
    deadline = time.monotonic() + max_wait_seconds
    consecutive_api_errors = 0
    while True:
        try:
            status, detail, failed_check = github_ci_status(repo, sha, checks)
            consecutive_api_errors = 0
        except (OSError, ValueError, TimeoutError, http.client.HTTPException) as error:
            consecutive_api_errors += 1
            detail = ("GitHub Actions API unavailable (" + str(consecutive_api_errors)
                      + "/3): " + type(error).__name__ + ": " + str(error)[:240])
            if consecutive_api_errors >= 3:
                print("GPTAuto exact-SHA CI unavailable: " + detail,
                      file=sys.stderr, flush=True)
                return "unavailable", detail, ""
            status, failed_check = "pending", ""
        if status != "pending":
            print("GPTAuto exact-SHA CI " + status + ": " + detail,
                  file=sys.stderr, flush=True)
            return status, detail, failed_check
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            detail = "Timed out waiting for exact-SHA GitHub Actions: " + detail
            print("GPTAuto exact-SHA CI timeout: " + detail,
                  file=sys.stderr, flush=True)
            return "timeout", detail, failed_check
        delay = min(5 if consecutive_api_errors else poll_seconds, remaining)
        if consecutive_api_errors:
            print("GPTAuto exact-SHA CI API retry: " + detail
                  + "; retrying in " + str(int(delay)) + "s",
                  file=sys.stderr, flush=True)
        else:
            print("GPTAuto exact-SHA CI pending: " + detail
                  + "; retrying in " + str(int(delay)) + "s",
                  file=sys.stderr, flush=True)
        time.sleep(delay)


def wait_for_github_ci(repo: str, sha: str, checks: tuple[str, ...],
                       *, max_wait_seconds: int = 900,
                       poll_seconds: int = 20) -> bool:
    """Backward-compatible boolean wrapper around the detailed CI waiter."""
    return wait_for_github_ci_result(
        repo, sha, checks, max_wait_seconds=max_wait_seconds,
        poll_seconds=poll_seconds,
    )[0] == "success"


def file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def image_runtime_sha(container: dict, key: str) -> str:
    env = container.get("Config", {}).get("Env") or []
    for entry in env:
        if entry.startswith(key + "="):
            value = entry[len(key) + 1:]
            if SHA.fullmatch(value):
                return value
    return ""


def verify_current_container(container_id: str, from_sha: str,
                             state_path: Path, image: str, env_key: str) -> None:
    try:
        state = read_json(state_path)
    except (OSError, ValueError, RuntimeError):
        # A linked, malformed or oversized state file is not deployment proof.
        state = {}
    if (state.get("deployed_sha") == from_sha and
        state.get("container_id") == container_id and
        state.get("image_id") == image):
        try:
            stamp = run("docker", "exec", container_id,
                        "cat", "/app/.gptauto-runtime-sha")
        except subprocess.CalledProcessError:
            stamp = ""
        if stamp == from_sha:
            return
    info = json.loads(run("docker", "inspect", container_id))[0]
    if image_runtime_sha(info, env_key) != from_sha:
        raise HotfixError(
            "Running image is not proven to match the previous deployed SHA; "
            "a full verified image deployment is required")


def wait_health(url: str, tries: int = 45) -> bool:
    for _ in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=4) as resp:
                if resp.status == 200 and resp.geturl() == url:
                    if not url.endswith("/version"):
                        return True
                    value = json.loads(resp.read(1024 * 1024))
                    server = value["server"]
                    if (value["object"] == "chat2api.version" and server["runtime_aligned"] is True
                            and server["runtime_version"] and server["runtime_version"] == server["expected_runtime_version"]):
                        return True
        except Exception:
            pass
        time.sleep(2)
    return False


def apply_hotfix(repo: str, checkout: Path, from_sha: str, target_sha: str,
                 container_name: str, state_file: Path, health_url: str) -> dict:
    if os.geteuid() != 0:
        raise HotfixError("Hotfix requires the existing host updater's root privileges")
    if repo not in MAP or not health_url.startswith("http://127.0.0.1:"):
        raise HotfixError("Unsupported container or non-loopback health target")
    if not SHA.fullmatch(from_sha) or not SHA.fullmatch(target_sha):
        raise HotfixError("Untrusted Git SHA")

    plan = plan_for_git(checkout, repo, from_sha, target_sha)
    if plan.mode != "runtime-hotfix":
        raise HotfixError("Change requires a different deployment mode: " + plan.mode)
    ci_status, ci_detail, failed_check = wait_for_github_ci_result(
        repo, target_sha, plan.required_checks)
    if ci_status != "success":
        raise HotfixError(
            ci_detail, ci_status=ci_status, failed_check=failed_check)

    info = json.loads(run("docker", "inspect", container_name))[0]
    cid = info["Id"]
    if not info.get("State", {}).get("Running", False):
        raise HotfixError("Target container is not running")
    image = info["Image"]
    source_prefix, destination_prefix, build_key = MAP[repo]
    verify_current_container(cid, from_sha, state_file, image, build_key)
    if not wait_health(health_url, tries=5):
        raise UnhealthyBaseline("Previous version was unhealthy before update")

    paths = []
    for file in plan.changed_files:
        if _metadata_only(file):
            continue
        if not file.startswith(source_prefix):
            raise HotfixError("Source outside permitted runtime prefix")
        rel = file.removeprefix(source_prefix)
        if not rel or "/" in rel.strip("/") and repo == "qnbot" and not rel.startswith("static/"):
            raise HotfixError("Unexpected nested runtime file")
        host = checkout / file
        destination = destination_prefix + rel
        if not host.is_file() or host.is_symlink():
            raise HotfixError("Non-regular changed file: " + file)
        # No new files, symlinks or missing old files in this initial overlay
        # implementation; the classifier must add image mode for those.
        old_blob = subprocess.check_output(
            ["git", "-C", str(checkout), "show", from_sha + ":" + file],
            timeout=25)
        expected = file_sha(host)
        current = run("docker", "exec", cid, "sha256sum", destination).split()[0]
        if current != hashlib.sha256(old_blob).hexdigest():
            raise HotfixError("Live file does not match old Git content: " + file)
        paths.append((file, host, destination, expected))

    validate_directory(state_file.parent, create=True, mode=0o755)
    backup_dir = Path(tempfile.mkdtemp(
        prefix="gptauto-hotfix-", dir=str(state_file.parent)))
    touched = []
    original_stamp = backup_dir / "original-runtime.sha"
    had_stamp = False
    try:
        try:
            run("docker", "cp", cid + ":/app/.gptauto-runtime-sha",
                str(original_stamp), timeout=20)
            had_stamp = True
        except subprocess.CalledProcessError:
            pass
        for i, (_file, host, destination, digest) in enumerate(paths):
            backup = backup_dir / (str(i) + ".original")
            run("docker", "cp", cid + ":" + destination, str(backup), timeout=35)
            touched.append((backup, destination))
            run("docker", "cp", str(host), cid + ":" + destination, timeout=35)
            actual = run("docker", "exec", cid, "sha256sum", destination).split()[0]
            if actual != digest:
                raise HotfixError("Docker copied file with unexpected SHA256: " + destination)
        code_path = "/app/app" if repo == "chat2api" else "/app"
        run("docker", "exec", cid, "python", "-m", "compileall", "-q",
            code_path, timeout=90)
        # Stamp file lives only inside this container, not in a shared data volume.
        # It disappears if the container is recreated from its previous image.
        stamp = backup_dir / "runtime.sha"
        stamp.write_text(target_sha + "\n", encoding="ascii")
        run("docker", "cp", str(stamp), cid + ":/app/.gptauto-runtime-sha")
        run("docker", "restart", cid, timeout=75)
        if not wait_health(health_url):
            raise HotfixError("New service failed the loopback health check")
        active = json.loads(run("docker", "inspect", cid))[0]
        if not active.get("State", {}).get("Running"):
            raise HotfixError("Container is not running after restart")
        if run("docker", "exec", cid, "cat", "/app/.gptauto-runtime-sha") != target_sha:
            raise HotfixError("Runtime stamp does not match the verified target after restart")
        metadata = {
            "schema": "gptauto.runtime-hotfix/v1", "repo": repo,
            "image_id": image, "container_id": cid,
            "previous_sha": from_sha, "deployed_sha": target_sha,
            "source": PROVIDER[repo], "changed_files": list(plan.changed_files),
            "backup": str(backup_dir),
        }
        write_json_atomic(state_file, metadata)
        return metadata
    except Exception as exc:
        failures = []
        for backup, destination in reversed(touched):
            try:
                run("docker", "cp", str(backup), cid + ":" + destination)
            except Exception as rollback_error:
                failures.append(str(rollback_error))
        try:
            if had_stamp:
                run("docker", "cp", str(original_stamp),
                    cid + ":/app/.gptauto-runtime-sha")
            else:
                run("docker", "exec", cid, "rm", "-f", "/app/.gptauto-runtime-sha")
            run("docker", "restart", cid, timeout=75)
            if not wait_health(health_url):
                failures.append("Health check failed after rollback")
        except Exception as rollback_error:
            failures.append(str(rollback_error))
        rollback_succeeded = not failures
        rollback_result = "succeeded" if rollback_succeeded else "failed"
        message = "Hotfix failed: " + str(exc)
        if rollback_succeeded:
            message += "; rollback succeeded and previous service passed health check"
        else:
            message += "; ROLLBACK FAILED/UNVERIFIED: " + " | ".join(failures)
        raise HotfixError(
            message,
            ci_status=getattr(exc, "ci_status", ""),
            failed_check=getattr(exc, "failed_check", ""),
            rollback_result=rollback_result,
            rollback_succeeded=rollback_succeeded,
        ) from exc


def main() -> int:
    p = argparse.ArgumentParser(description="Transactional GPTAuto host-side Docker hotfix")
    p.add_argument("--repo", choices=sorted(MAP), required=True)
    p.add_argument("--worktree", type=Path)
    p.add_argument("--from-sha", default="")
    p.add_argument("--target-sha", required=True)
    p.add_argument("--container")
    p.add_argument("--state-file", type=Path)
    p.add_argument("--health-url")
    p.add_argument("--baseline-only", action="store_true",
                   help="Check whether an existing container can be hotpatched; no mutation")
    p.add_argument("--check-ci-only", action="store_true",
                   help="Wait for exact-SHA required GitHub Actions without touching Docker")
    p.add_argument("--required-check", action="append", default=[])
    p.add_argument("--ci-max-wait-seconds", type=int, default=900)
    p.add_argument("--ci-poll-seconds", type=int, default=20)
    args = p.parse_args()

    if args.check_ci_only:
        status, detail, failed_check = wait_for_github_ci_result(
            args.repo, args.target_sha, tuple(args.required_check),
            max_wait_seconds=args.ci_max_wait_seconds,
            poll_seconds=args.ci_poll_seconds,
        )
        print(json.dumps({
            "status": status,
            "ci_status": status,
            "detail": detail,
            "error": "" if status == "success" else detail,
            "failed_check": failed_check,
            "rollback_result": "not_required",
            "rollback_succeeded": False,
        }, ensure_ascii=False))
        return 0 if status == "success" else 3

    if (args.worktree is None or not SHA.fullmatch(args.from_sha)
            or not args.container or args.state_file is None or not args.health_url):
        p.error("normal hotfix requires --worktree, --from-sha, --container, --state-file and --health-url")

    if args.baseline_only:
        try:
            info = json.loads(run("docker", "inspect", args.container))[0]
            if not info.get("State", {}).get("Running"):
                raise HotfixError("Container is not running")
            verify_current_container(info["Id"], args.from_sha,
                                     args.state_file, info["Image"],
                                     MAP[args.repo][2])
            print(json.dumps({"mode": "runtime-hotfix",
                              "reason": "Exact live source baseline verified"}))
        except (OSError, ValueError, HotfixError, subprocess.SubprocessError) as error:
            print(json.dumps({"mode": "verified-image", "reason": str(error)}))
        return 0
    try:
        result = apply_hotfix(args.repo, args.worktree, args.from_sha,
                              args.target_sha, args.container,
                              args.state_file, args.health_url)
        print(json.dumps(result, ensure_ascii=False))
    except (HotfixError, OSError, ValueError, subprocess.SubprocessError) as error:
        payload = {
            "error": str(error),
            "status": "failed",
            "ci_status": getattr(error, "ci_status", ""),
            "failed_check": getattr(error, "failed_check", ""),
            "rollback_result": getattr(error, "rollback_result", "not_required"),
            "rollback_succeeded": bool(getattr(error, "rollback_succeeded", False)),
        }
        if isinstance(error, UnhealthyBaseline):
            payload.update(failure_kind="unhealthy_baseline", mutated=False)
        if payload["rollback_succeeded"]:
            payload["rollback_commit"] = args.from_sha
        print(json.dumps(payload, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())