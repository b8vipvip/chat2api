from __future__ import annotations

import asyncio
import json
import os
import re
import stat
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .admin_auth import SESSION_COOKIE
from .runtime_contract import CHROME_BRIDGE_BUNDLE_VERSION, CHROME_BRIDGE_VERSION, SERVER_RUNTIME_VERSION
from .runtime_code_identity import runtime_code_sha as active_runtime_code_sha
from .private_storage import open_private_regular_file, private_file_lock, read_private_bytes, write_private_bytes_atomic


ASSET_PATH = "/assets/chat2api-server-update.js"
FETCH_GUARD_ASSET_PATH = "/assets/chat2api-server-update-fetch-guard.js"
GITHUB_REPOSITORY = "b8vipvip/chat2api"
GITHUB_MAIN_API = f"https://api.github.com/repos/{GITHUB_REPOSITORY}/commits/main"
GITHUB_SMART_REFS = f"https://github.com/{GITHUB_REPOSITORY}.git/info/refs?service=git-upload-pack"
UPDATE_REQUEST_NAME = "admin-update-request.json"
UPDATE_STATUS_NAME = "admin-update-status.json"
UPDATE_LOG_NAME = "admin-update.log"
UPDATER_MARKER_NAME = "admin-updater-installed.json"
DEPLOYMENT_NAME = "deployment.json"
PIN_INDEX_NAME = "server-pinned-releases.json"
PIN_DIR_NAME = "server-pinned-releases"
PIN_ID_PATTERN = re.compile(r"^pin_[0-9a-f]{18}$")
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
# Even an explicit UI refresh respects this short anti-stampede window. The old
# terminal-state polling path could otherwise bypass the cache every few seconds.
REMOTE_CACHE_SECONDS = 60.0
IMAGE_PREPARATION_SOURCES = frozenset({
    "ghcr-verified", "local-build-cache", "local-build-no-cache",
    "local-build-renderer-mirror-cache", "local-build-renderer-mirror-no-cache",
})


async def _response_bytes(response: Response) -> bytes:
    body = getattr(response, "body", None)
    if body is not None:
        return bytes(body)
    chunks: list[bytes] = []
    iterator = getattr(response, "body_iterator", None)
    if iterator is not None:
        async for chunk in iterator:
            chunks.append(chunk.encode() if isinstance(chunk, str) else bytes(chunk))
    return b"".join(chunks)


def _read_json(path: Path) -> dict[str, Any]:
    try:
        stored = read_private_bytes(path)
        if stored is None:
            return {}
        payload = json.loads(stored.decode("utf-8"))
    except (OSError, ValueError, RuntimeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    write_private_bytes_atomic(path, encoded)


def _tail_log(path: Path, max_lines: int = 180, max_chars: int = 120_000) -> list[str]:
    try:
        fd = open_private_regular_file(path, os.O_RDONLY)
    except (OSError, RuntimeError):
        return []
    try:
        with os.fdopen(fd, "rb") as handle:
            metadata = os.fstat(handle.fileno())
            handle.seek(max(0, metadata.st_size - max_chars * 4))
            text = handle.read(max_chars * 4).decode("utf-8", errors="replace")[-max_chars:]
    except OSError:
        return []
    return [line.rstrip() for line in text.splitlines() if line.strip()][-max_lines:]


def _data_dir(app: FastAPI) -> Path:
    return Path(app.state.settings.data_dir)


def _image_source(value: Any) -> str:
    return value if isinstance(value, str) and value in IMAGE_PREPARATION_SOURCES else ""


def _status_payload(app: FastAPI) -> dict[str, Any]:
    data_dir = _data_dir(app)
    raw = _read_json(data_dir / UPDATE_STATUS_NAME)
    marker = _read_json(data_dir / UPDATER_MARKER_NAME)
    status = str(raw.get("status") or "idle")
    return {
        "status": status,
        "stage": str(raw.get("stage") or ""),
        "percent": max(0, min(int(raw.get("percent") or 0), 100)),
        "message": str(raw.get("message") or ""),
        "request_id": str(raw.get("request_id") or ""),
        "operation": str(raw.get("operation") or "update"),
        "pin_id": str(raw.get("pin_id") or ""),
        "started_at": str(raw.get("started_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
        "completed_at": str(raw.get("completed_at") or ""),
        "from_commit": str(raw.get("from_commit") or ""),
        "target_commit": str(raw.get("target_commit") or ""),
        "deployed_commit": str(raw.get("deployed_commit") or ""),
        "rollback_commit": str(raw.get("rollback_commit") or ""),
        "rollback_succeeded": bool(raw.get("rollback_succeeded", False)),
        "rollback_result": str(raw.get("rollback_result") or "not_required"),
        "error_detail": str(raw.get("error_detail") or "")[:1200],
        "failed_check": str(raw.get("failed_check") or "")[:240],
        "ci_status": str(raw.get("ci_status") or ""),
        "use_engine_progress": str(raw.get("operation") or "update") == "update" and raw.get("use_engine_progress") is True,
        "prepared_image_source": _image_source(raw.get("prepared_image_source")),
        "deployed_image_source": _image_source(raw.get("deployed_image_source")) if status == "succeeded" else "",
        "updater_installed": bool(marker.get("installed")),
        "updater_mode": str(marker.get("mode") or ""),
        "logs": _tail_log(data_dir / UPDATE_LOG_NAME),
    }

def _pinned_releases(data_dir: Path) -> list[dict[str, Any]]:
    raw = _read_json(data_dir / PIN_INDEX_NAME)
    entries = raw.get("pins") if isinstance(raw.get("pins"), list) else []
    result: list[dict[str, Any]] = []
    for item in entries[:500]:
        if not isinstance(item, dict): continue
        pin_id = str(item.get("id") or "")
        commit = str(item.get("commit") or "")
        bundle_file = str(item.get("bundle_file") or "")
        if not PIN_ID_PATTERN.fullmatch(pin_id) or not SHA_PATTERN.fullmatch(commit): continue
        if bundle_file != f"{pin_id}.bundle": continue
        size_bytes = item.get("size_bytes")
        if not isinstance(size_bytes, int) or size_bytes <= 0: continue
        available = False
        try:
            metadata = (data_dir / PIN_DIR_NAME / bundle_file).lstat()
            available = stat.S_ISREG(metadata.st_mode) and metadata.st_nlink == 1 and metadata.st_size == size_bytes
        except OSError: pass
        verified = bool(item.get("verified")) and bool(re.fullmatch(r"[0-9a-f]{64}",str(item.get("bundle_sha256") or "")))
        result.append({
            "id":pin_id,"name":str(item.get("name") or ""),"version":str(item.get("version") or ""),
            "commit":commit,"short_commit":commit[:12],"created_at":str(item.get("created_at") or ""),
            "kind":str(item.get("kind") or "manual"),"size_bytes":size_bytes,
            "verified":verified,"available":available and verified,
        })
    result.sort(key=lambda item:item["created_at"],reverse=True)
    return result


def _git_smart_main_sha(body: bytes) -> str:
    """Extract refs/heads/main from a Git smart-HTTP v0 advertisement."""
    cursor = 0
    target = b"refs/heads/main"
    while cursor + 4 <= len(body):
        prefix = body[cursor : cursor + 4]
        cursor += 4
        try:
            size = int(prefix, 16)
        except ValueError:
            return ""
        if size == 0:
            continue
        if size < 4 or cursor + size - 4 > len(body):
            return ""
        packet = body[cursor : cursor + size - 4]
        cursor += size - 4
        line = packet.rstrip(b"\n")
        if b"\x00" in line:
            line = line.split(b"\x00", 1)[0]
        fields = line.split()
        if len(fields) >= 2 and fields[1] == target:
            sha = fields[0].decode("ascii", errors="ignore").lower()
            if len(sha) == 40 and all(ch in "0123456789abcdef" for ch in sha):
                return sha
    return ""


def _cached_remote_main(app: FastAPI) -> dict[str, Any] | None:
    cache = getattr(app.state, "server_update_remote_cache", None)
    if isinstance(cache, dict) and time.monotonic() - float(cache.get("at") or 0) < REMOTE_CACHE_SECONDS:
        value = cache.get("value")
        if isinstance(value, dict):
            return value
    return None


async def _remote_main(app: FastAPI, *, refresh: bool = False) -> dict[str, Any]:
    # Explicit refresh also respects the existing short anti-stampede window.
    cached = _cached_remote_main(app)
    if cached is not None:
        return cached
    lock = getattr(app.state, "server_update_remote_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        app.state.server_update_remote_lock = lock
    async with lock:
        # Concurrent cold/expired overview calls share the completed lookup,
        # including an honest failure. Cancellation releases the lock and
        # never caches incomplete evidence.
        cached = _cached_remote_main(app)
        if cached is not None:
            return cached
        result = await _fetch_remote_main()
        app.state.server_update_remote_cache = {"at": time.monotonic(), "value": result}
        return result


async def _fetch_remote_main() -> dict[str, Any]:
    smart_error = ""
    result: dict[str, Any] | None = None
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            response = await client.get(
                GITHUB_SMART_REFS,
                headers={
                    "Accept": "application/x-git-upload-pack-advertisement",
                    "User-Agent": "chat2api-server-update-check",
                },
            )
            response.raise_for_status()
            sha = _git_smart_main_sha(response.content)
            if not sha:
                raise ValueError("Git smart HTTP response did not advertise refs/heads/main")
        result = {
            "ok": True,
            "sha": sha,
            "short_sha": sha[:12],
            "message": "通过 Git Smart HTTP 检查 main（不消耗 GitHub REST API 配额）",
            "url": f"https://github.com/{GITHUB_REPOSITORY}/commit/{sha}",
            "source": "git-smart-http",
        }
    except Exception as exc:
        smart_error = str(exc)[:240]

    # Smart HTTP is the normal path for this public repository. Keep a REST API
    # fallback for unusual proxies/private deployments. An optional token raises
    # the REST rate limit, but no token/deploy key is required for the public repo.
    if result is None:
        try:
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": "chat2api-server-update-check",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            token = str(os.getenv("CHAT2API_GITHUB_TOKEN") or "").strip()
            if token:
                headers["Authorization"] = f"Bearer {token}"
            async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
                response = await client.get(GITHUB_MAIN_API, headers=headers)
                response.raise_for_status()
                payload = response.json()
            sha = payload.get("sha") if isinstance(payload, dict) else None
            if not isinstance(sha, str) or not SHA_PATTERN.fullmatch(sha):
                raise ValueError("GitHub API response did not identify a valid main commit")
            commit = payload.get("commit")
            raw_message = commit.get("message") if isinstance(commit, dict) else None
            lines = raw_message[:240].splitlines() if isinstance(raw_message, str) else []
            message = lines[0] if lines else "通过 GitHub REST API 检查 main"
            result = {
                "ok": True,
                "sha": sha,
                "short_sha": sha[:12],
                "message": message,
                "url": f"https://github.com/{GITHUB_REPOSITORY}/commit/{sha}",
                "source": "github-rest-api",
            }
        except Exception as exc:
            rest_error = str(exc)[:240]
            result = {
                "ok": False,
                "sha": "",
                "short_sha": "",
                "message": "",
                "url": "",
                "error": f"Git Smart HTTP: {smart_error}; GitHub API fallback: {rest_error}"[:480],
            }

    return result


def install_server_update_patch(app: FastAPI) -> FastAPI:
    if getattr(app.state, "server_update_patch_installed", False):
        return app
    app.state.server_update_patch_installed = True

    def admin(request: Request) -> None:
        sessions = getattr(app.state, "admin_sessions", None)
        if not sessions or not sessions.authenticate(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(401, "Administrator session required")

    def queue_host_operation(action: str, fields: dict[str, Any], *, use_build_cache: bool = True,
                             use_engine_progress: bool = False) -> JSONResponse:
        data_dir = _data_dir(app)
        data_dir.mkdir(parents=True, exist_ok=True)
        # The terminal holds this lock before fetching main, when the old
        # status can still read "succeeded". Never block the ASGI loop on it.
        try:
            with private_file_lock(data_dir / ".admin-update-bootstrap.lock", blocking=False):
                return enqueue(data_dir, action, fields, use_build_cache, use_engine_progress)
        except BlockingIOError:
            raise HTTPException(409, "主机更新助手正在执行任务，请等待本次任务完成")

    def enqueue(data_dir: Path, action: str, fields: dict[str, Any], use_build_cache: bool,
                use_engine_progress: bool):
        # This flag is scoped to a normal update with release-image preference;
        # it never enables registry pulls for restore/rollback or no-cache builds.
        engine_progress = action == "update" and use_build_cache and use_engine_progress is True
        with private_file_lock(data_dir / ".server_update.lockfile"):
            marker = _read_json(data_dir / UPDATER_MARKER_NAME)
            if not marker.get("installed"):
                raise HTTPException(409, "主机更新助手尚未安装，请先执行控制台显示的一次性安装命令")
            current = _status_payload(app)
            if current.get("status") in {"queued", "running"} or (data_dir / UPDATE_REQUEST_NAME).exists():
                raise HTTPException(409, "已有服务端任务正在执行")
            request_id = f"upd_{uuid.uuid4().hex[:18]}"
            now = datetime.now(timezone.utc).isoformat()
            pin_id = str(fields.get("pin_id") or "")
            _write_json_atomic(data_dir / UPDATE_STATUS_NAME, {
                "status":"queued","stage":"queued","percent":1,
                "message":"服务端任务已提交，等待主机更新助手接管",
                "request_id":request_id,"operation":action,"pin_id":pin_id,
                "started_at":now,"updated_at":now,"completed_at":"",
                "error_detail":"","failed_check":"",
                "ci_status":"pending" if action in {"update","restore"} else "not_required",
                "use_engine_progress":engine_progress,
                "rollback_result":"not_required","rollback_succeeded":False,
            })
            request_payload = {
                "request_id":request_id,"requested_at":now,"repository":GITHUB_REPOSITORY,
                "branch":"main","action":action,**fields,
            }
            if action in {"update","restore"}: request_payload["use_build_cache"] = use_build_cache
            if action == "update": request_payload["use_engine_progress"] = engine_progress
            _write_json_atomic(data_dir / UPDATE_REQUEST_NAME,request_payload)
        response_payload={"ok":True,"request_id":request_id,"status":"queued","operation":action}
        if action in {"update","restore"}: response_payload["use_build_cache"]=use_build_cache
        if action == "update": response_payload["use_engine_progress"] = engine_progress
        return JSONResponse(response_payload,status_code=202)

    @app.get("/api/admin/server-update")
    async def server_update_overview(request: Request, refresh: int = 0) -> dict[str, Any]:
        admin(request)
        data_dir = _data_dir(app)
        # A remote check may await network I/O while the host finishes an
        # update. Sample locally only after that await, and read status before
        # deployment: the host writes deployment before reporting success.
        # Never hide a real mismatch by substituting an asserted target SHA.
        remote = await _remote_main(app, refresh=bool(refresh))
        status = _status_payload(app)
        deployment = _read_json(data_dir / DEPLOYMENT_NAME)
        marker = _read_json(data_dir / UPDATER_MARKER_NAME)
        # Image IDs and immutable registry references are host-only receipt
        # evidence. Preserve the existing public deployment metadata without
        # exposing the newly added private receipt through the refresh API.
        public_deployment = {key: value for key, value in deployment.items() if key != "image_preparation"}
        # Share the same container-authoritative revision resolver used
        # when creating and filtering per-request provenance.
        runtime_code_sha = active_runtime_code_sha()
        deployed_commit = str(deployment.get("commit") or "") or runtime_code_sha
        remote_sha = str(remote.get("sha") or "")
        return {
            "repository": GITHUB_REPOSITORY,
            "branch": "main",
            "server_runtime_version": SERVER_RUNTIME_VERSION,
            "chrome_bridge_version": CHROME_BRIDGE_VERSION,
            "chrome_bundle_version": CHROME_BRIDGE_BUNDLE_VERSION,
            "deployed_commit": deployed_commit,
            "runtime_code_sha": runtime_code_sha,
            "runtime_drift": bool(runtime_code_sha and deployed_commit and runtime_code_sha != deployed_commit),
            "deployed_short_commit": deployed_commit[:12],
            "deployment": public_deployment,
            "pinned_releases": _pinned_releases(data_dir),
            "remote": remote,
            "update_available": bool(deployed_commit and remote_sha and deployed_commit != remote_sha),
            "updater": {
                "installed": bool(marker.get("installed")),
                "mode": str(marker.get("mode") or ""),
                "installed_at": str(marker.get("installed_at") or ""),
                "app_dir": str(marker.get("app_dir") or "/opt/chat2api"),
                "install_command": "sudo bash /opt/chat2api/scripts/install_chat2api_server_updater.sh",
            },
            "status": status,
        }

    @app.get("/api/admin/server-update/status")
    async def server_update_status(request: Request) -> dict[str, Any]:
        admin(request)
        return _status_payload(app)

    @app.post("/api/admin/server-update/start")
    async def server_update_start(request: Request) -> JSONResponse:
        admin(request)
        try: body = await request.json()
        except Exception: body = {}
        if not isinstance(body,dict): body={}
        use_engine_progress = body.get("use_engine_progress", False)
        if type(use_engine_progress) is not bool:
            raise HTTPException(400, "use_engine_progress must be a JSON boolean")
        use_build_cache = body.get("use_build_cache") is not False
        if use_engine_progress and not use_build_cache:
            raise HTTPException(400, "Engine progress requires release-image preference (use_build_cache=true)")
        return queue_host_operation("update", {}, use_build_cache=use_build_cache,
                                    use_engine_progress=use_engine_progress)

    @app.post("/api/admin/server-update/pin")
    async def server_update_pin(request: Request) -> JSONResponse:
        admin(request)
        runtime_sha=active_runtime_code_sha()
        if not SHA_PATTERN.fullmatch(runtime_sha or ""):
            raise HTTPException(409,"当前运行容器没有可验证的代码 SHA，暂不能定版")
        try: body=await request.json()
        except Exception: body={}
        if not isinstance(body,dict): body={}
        raw_name=str(body.get("name") or "")
        name=re.sub(r"[\x00-\x1f\x7f]","",raw_name)[:80].strip()
        pin_id=f"pin_{uuid.uuid4().hex[:18]}"
        return queue_host_operation("pin",{
            "pin_id":pin_id,"name":name,"runtime_sha":runtime_sha,"version":SERVER_RUNTIME_VERSION,
        })

    @app.post("/api/admin/server-update/restore")
    async def server_update_restore(request: Request) -> JSONResponse:
        admin(request)
        try: body=await request.json()
        except Exception: body={}
        if not isinstance(body,dict): body={}
        if body.get("confirm") is not True: raise HTTPException(400,"恢复操作需要明确确认")
        if "use_engine_progress" in body and body["use_engine_progress"] is not False:
            raise HTTPException(400, "Engine progress is only available for normal updates")
        pin_id=str(body.get("pin_id") or "")
        if not PIN_ID_PATTERN.fullmatch(pin_id): raise HTTPException(400,"无效的定版 ID")
        selected=next((item for item in _pinned_releases(_data_dir(app)) if item["id"]==pin_id),None)
        if not selected: raise HTTPException(404,"找不到指定的定版记录")
        if not selected.get("verified") or not selected.get("available"):
            raise HTTPException(409,"定版备份缺失或未通过完整性校验，拒绝恢复")
        return queue_host_operation("restore",{"pin_id":pin_id,"version":SERVER_RUNTIME_VERSION},use_build_cache=True)

    @app.post('/api/admin/server-update/pins/remove')
    async def server_update_remove_pin(request: Request) -> JSONResponse:
        admin(request)
        try: body=await request.json()
        except Exception: body={}
        if not isinstance(body,dict) or body.get('confirm') is not True:
            raise HTTPException(400,'移除定版需要明确确认')
        pin_id=str(body.get('pin_id') or '')
        if not PIN_ID_PATTERN.fullmatch(pin_id): raise HTTPException(400,'无效的定版 ID')
        data_dir = _data_dir(app)
        if not any(item['id']==pin_id for item in _pinned_releases(data_dir)):
            marker = _read_json(data_dir / PIN_DIR_NAME / f".remove-{pin_id}.json")
            if (marker.get("schema") != "chat2api.server-pin-removal/v1"
                    or marker.get("id") != pin_id or marker.get("bundle_file") != f"{pin_id}.bundle"):
                raise HTTPException(404,'找不到指定的定版记录')
            if marker.get("status") == "completed":
                return JSONResponse({"ok":True,"status":"succeeded","operation":"remove-pin","already_removed":True})
            if marker.get("status") != "pending":
                raise HTTPException(409,"定版移除事务状态异常")
        return queue_host_operation('remove-pin',{'pin_id':pin_id})

    @app.get("/api/admin/server-update/pins")
    async def server_update_pins(request: Request) -> dict[str,Any]:
        admin(request)
        return {"pinned_releases":_pinned_releases(_data_dir(app))}

    @app.get(FETCH_GUARD_ASSET_PATH, include_in_schema=False)
    async def admin_server_update_fetch_guard_js() -> Response:
        source = Path(__file__).with_name("admin_server_update_fetch_guard.js").read_text(encoding="utf-8")
        return Response(source, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.get(ASSET_PATH, include_in_schema=False)
    async def admin_server_update_js() -> Response:
        source = Path(__file__).with_name("admin_server_update.js").read_text(encoding="utf-8")
        return Response(source, media_type="application/javascript", headers={"Cache-Control": "no-store"})

    @app.middleware("http")
    async def inject_server_update_console(request: Request, call_next):
        response = await call_next(request)
        if request.url.path != "/admin" or "text/html" not in response.headers.get("content-type", ""):
            return response
        raw = await _response_bytes(response)
        text = raw.decode("utf-8", errors="replace")
        guard = f'<script src="{FETCH_GUARD_ASSET_PATH}"></script>'
        marker = f'<script src="{ASSET_PATH}"></script>'
        if marker not in text:
            text = text.replace("</body>", guard + marker + "</body>")
        elif guard not in text:
            text = text.replace(marker, guard + marker)
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower() not in {"content-length", "content-type"}
        }
        headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
        return Response(text, status_code=response.status_code, media_type="text/html", headers=headers)

    return app
