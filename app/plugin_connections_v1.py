"""Per-user OAuth connections and bounded read/write tools for Web Chat plugins.

Provider endpoints are fixed in code. OAuth client secrets and user tokens are
encrypted with the installation data secret and are never returned to browsers.
"""
from __future__ import annotations

import asyncio
import base64
import difflib
from email.utils import parsedate_to_datetime
import hashlib
import io
import html
import json
import re
import secrets
import stat
import sqlite3
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, unquote, urlencode, urljoin, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .admin_audit import AdminAuditError, AdminAuditStore
from .admin_auth import SESSION_COOKIE, same_origin_admin_request
from .api_keys import _fernet, load_or_create_data_secret
from .private_storage import secure_private_sqlite_files
from .user_commerce import USER_SESSION_COOKIE


_PRIVATE_HEADERS = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
_GITHUB_REPO = re.compile(r"^(?!\.{1,2}/)[A-Za-z0-9_.-]{1,100}/(?!\.{1,2}$)[A-Za-z0-9_.-]{1,100}$")
_GITHUB_WRITE_TOOL_NAMES = {
    "create_file", "update_file", "delete_file", "create_branch",
    "create_pull_request", "update_pull_request", "merge_pull_request",
}
_GMAIL_ID = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_SLACK_CHANNEL_ID = re.compile(r"^[CDG][A-Z0-9]{8,24}$")
_SLACK_TIMESTAMP = re.compile(r"^\d{10}\.\d{6}$")
_SLACK_USER_SCOPES = (
    "search:read", "channels:history", "groups:history", "im:history", "mpim:history",
)


def _slack_missing_scopes(tool_name: str, granted_scopes: Any, channel: str = "") -> list[str]:
    scopes = set(_scope_list(granted_scopes))
    if tool_name == "search_messages":
        required = {"search:read"}
    elif tool_name == "get_thread":
        prefix = channel[:1]
        if prefix == "C":
            required = {"channels:history"}
        elif prefix == "D":
            required = {"im:history"}
        elif prefix == "G":
            return [] if scopes.intersection({"groups:history", "mpim:history"}) else ["groups:history or mpim:history"]
        else:
            required = set()
    else:
        required = set()
    return sorted(required - scopes)


def _slack_channel_id(value: Any) -> str:
    channel = value.strip() if isinstance(value, str) else ""
    if not _SLACK_CHANNEL_ID.fullmatch(channel):
        raise HTTPException(422, "channel must be a valid Slack conversation ID", headers=_PRIVATE_HEADERS)
    return channel


def _slack_timestamp(value: Any) -> str:
    timestamp = value.strip() if isinstance(value, str) else ""
    if not _SLACK_TIMESTAMP.fullmatch(timestamp):
        raise HTTPException(422, "ts must be a Slack message timestamp", headers=_PRIVATE_HEADERS)
    return timestamp


def _slack_cursor(value: Any) -> str | None:
    if value is None:
        return None
    if (not isinstance(value, str) or not value or len(value) > 1024
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise HTTPException(422, "cursor must be a valid Slack cursor", headers=_PRIVATE_HEADERS)
    return value


def _slack_response(payload: Any, store: Any, user_id: str) -> dict[str, Any]:
    if isinstance(payload, dict) and payload.get("ok") is True:
        return payload
    error = str(payload.get("error") or "unknown_error") if isinstance(payload, dict) else "invalid_response"
    if error in {"invalid_auth", "not_authed", "token_revoked", "account_inactive"}:
        store.disconnect(user_id, "slack")
        raise HTTPException(409, "Slack 授权已失效，请重新连接账户", headers=_PRIVATE_HEADERS)
    if error == "missing_scope":
        raise HTTPException(403, "Slack OAuth 缺少所需只读权限，请重新连接并授予权限", headers=_PRIVATE_HEADERS)
    if error in {"channel_not_found", "message_not_found", "thread_not_found", "no_such_channel"}:
        raise HTTPException(404, "Slack 未找到该会话或消息，或当前账户无权访问", headers=_PRIVATE_HEADERS)
    if error in {"ratelimited", "rate_limited"}:
        raise HTTPException(429, "Slack API 请求过于频繁，请稍后重试", headers=_PRIVATE_HEADERS)
    raise HTTPException(502, "Slack 服务暂时不可用，请稍后重试", headers=_PRIVATE_HEADERS)


def _github_repo_name(value: Any) -> str:
    repository = value.strip() if isinstance(value, str) else ""
    if not _GITHUB_REPO.fullmatch(repository):
        raise HTTPException(422, "repository must be an exact owner/repo", headers=_PRIVATE_HEADERS)
    return repository


def _github_resource_number(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 2_147_483_647:
        raise HTTPException(422, "Issue or Pull Request number must be a positive integer", headers=_PRIVATE_HEADERS)
    return value

def _github_run_id(value: Any) -> int:
    if type(value) is not int or not 1 <= value <= 9_007_199_254_740_991:
        raise HTTPException(422, "Workflow run ID must be a positive safe integer", headers=_PRIVATE_HEADERS)
    return value


def _github_cursor(value: Any) -> str | None:
    if value is None:
        return None
    if (not isinstance(value, str) or not value or len(value) > 1024
        or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise HTTPException(422, "cursor must be a valid opaque GitHub cursor", headers=_PRIVATE_HEADERS)
    return value


def _github_node_id(value: Any) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 200
        or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise HTTPException(422, "thread_id must be a valid GitHub node ID", headers=_PRIVATE_HEADERS)
    return value.strip()


def _github_file_path(value: Any) -> tuple[str, str]:
    path = value.strip() if isinstance(value, str) else ""
    parts = path.split("/")
    if (
        not path or len(path) > 500 or path.startswith("/")
        or any(part in {"", ".", ".."} for part in parts)
        or any(ord(char) < 32 or ord(char) == 127 for char in path)
        or "\\" in path
    ):
        raise HTTPException(422, "path must be a relative repository file path", headers=_PRIVATE_HEADERS)
    return path, "/".join(quote(part, safe="") for part in parts)


def _github_ref(value: Any) -> str | None:
    if value is None:
        return None
    if (
        not isinstance(value, str) or not value.strip() or len(value) > 255
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise HTTPException(422, "ref must be a valid branch, tag or commit reference", headers=_PRIVATE_HEADERS)
    return value.strip()


_GITHUB_WRITE_TOOLS = frozenset({
    "create_file", "update_file", "delete_file", "create_branch",
    "create_pull_request", "update_pull_request", "merge_pull_request",
})
_GITHUB_MAX_ASSET_BYTES = 20 * 1024 * 1024


def _github_branch_name(value: Any, field: str = "branch") -> str:
    branch = value.strip() if isinstance(value, str) else ""
    parts = branch.split("/")
    if (
        not branch or len(branch) > 240 or branch.startswith("/") or branch.endswith("/")
        or "//" in branch or ".." in branch or "@{" in branch
        or branch.endswith(".")
        or any(char.isspace() or char in "~^:?*[]\\" or ord(char) < 32 or ord(char) == 127 for char in branch)
        or any(not part or part.startswith(".") or part.endswith(".lock") for part in parts)
    ):
        raise HTTPException(422, f"{field} must be a valid Git branch name", headers=_PRIVATE_HEADERS)
    return branch


def _github_blob_sha(value: Any, field: str = "sha") -> str:
    sha = value.strip().lower() if isinstance(value, str) else ""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise HTTPException(422, f"{field} must be a full 40-character Git object SHA", headers=_PRIVATE_HEADERS)
    return sha


def _github_commit_message(value: Any) -> str:
    message = value.strip() if isinstance(value, str) else ""
    if not message or len(message) > 200 or any(ord(char) < 32 and char not in "\t" for char in message):
        raise HTTPException(422, "message must contain 1-200 printable characters", headers=_PRIVATE_HEADERS)
    return message


def _github_download_url(value: Any, base_url: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise HTTPException(502, "GitHub 日志下载地址无效", headers=_PRIVATE_HEADERS)
    absolute = urljoin(base_url, value)
    try:
        parsed = urlsplit(absolute)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError as exc:
        raise HTTPException(502, "GitHub 日志下载地址无效", headers=_PRIVATE_HEADERS) from exc
    trusted_host = (
        host in {"github.com", "githubusercontent.com", "actions.githubusercontent.com"}
        or host.endswith((".githubusercontent.com", ".actions.githubusercontent.com",
                          ".amazonaws.com", ".blob.core.windows.net"))
    )
    if (parsed.scheme != "https" or not trusted_host or parsed.username or parsed.password
            or port not in (None, 443) or not parsed.path or parsed.fragment):
        raise HTTPException(502, "GitHub 返回了不安全的日志下载地址", headers=_PRIVATE_HEADERS)
    return absolute


def _github_log_excerpt(value: str, limit: int = 24000) -> tuple[str, list[str], int, bool]:
    lines = value.splitlines()
    markers = [
        index for index, line in enumerate(lines)
        if re.search(r"(?i)(\b(?:error|failed|failure|traceback|exception|assertionerror|fatal)\b|exit code|process completed with exit code)", line)
    ]
    selected: set[int] = set()
    for index in markers[-6:]:
        selected.update(range(max(0, index - 2), min(len(lines), index + 5)))
    selected.update(range(max(0, len(lines) - 60), len(lines)))
    excerpt = "\n".join(f"[{index + 1}] {lines[index]}" for index in sorted(selected))
    truncated = len(excerpt) > limit or len(lines) > len(selected)
    if len(excerpt) > limit:
        excerpt = excerpt[-limit:]
    return excerpt, [lines[index][:300] for index in markers[-12:]], len(lines), truncated


def _github_artifact_redact(value: str) -> str:
    value = re.sub(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b", "[REDACTED_GITHUB_TOKEN]", value)
    value = re.sub(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b", "[REDACTED_GITHUB_TOKEN]", value)
    value = re.sub(r"(?i)(\bBearer\s+)[A-Za-z0-9._~+/-]{16,}", r"\1[REDACTED]", value)
    value = re.sub(
        r"""(?i)(["']?(?:password|passwd|pwd|secret|client[_-]?secret|private[_-]?key|api[_-]?key|access[_-]?token|refresh[_-]?token|github[_-]?token|aws[_-]?secret[_-]?access[_-]?key|aws[_-]?session[_-]?token|session[_-]?token|auth[_-]?token|database[_-]?url|connection[_-]?string|webhook[_-]?secret|signing[_-]?key|jwt[_-]?secret)["']?\s*[:=]\s*["']?)[^"' ,;}\r\n]{8,}""",
        r"\1[REDACTED]",
        value,
    )
    value = re.sub(
        r"(?i)\b([a-z][a-z0-9+.-]*://[^:/\s]+:)[^@/\s?#]+(@)",
        r"\1[REDACTED]\2",
        value,
    )
    value = re.sub(
        r"-----BEGIN ([A-Z ]*PRIVATE KEY)-----.*?-----END \1-----",
        "[REDACTED_PRIVATE_KEY]",
        value,
        flags=re.DOTALL,
    )
    value = re.sub(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "[REDACTED_AWS_KEY]", value)
    value = re.sub(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b", "[REDACTED_SLACK_TOKEN]", value)
    value = re.sub(r"\bAIza[0-9A-Za-z_-]{35}\b", "[REDACTED_GOOGLE_API_KEY]", value)
    value = re.sub(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}\b", "[REDACTED_OPENAI_KEY]", value)
    value = re.sub(
        r"\b(?:npm_[A-Za-z0-9]{20,}|pypi-[A-Za-z0-9_-]{20,}|glpat-[A-Za-z0-9_-]{20,})\b",
        "[REDACTED_PACKAGE_TOKEN]",
        value,
    )
    return value

def _github_artifact_archive_result(
    archive_bytes: bytes, *, repository: str, run_id: int, artifact_id: int,
    file_path: str | None = None, offset: int = 0,
) -> dict[str, Any]:
    if not isinstance(archive_bytes, bytes) or not archive_bytes or len(archive_bytes) > _GITHUB_MAX_ASSET_BYTES:
        raise HTTPException(413, "GitHub Actions Artifact ZIP 超出下载大小限制", headers=_PRIVATE_HEADERS)
    try:
        with zipfile.ZipFile(io.BytesIO(archive_bytes), "r") as archive:
            infos = archive.infolist()
            if len(infos) > 5000:
                raise HTTPException(413, "GitHub Actions Artifact 文件条目过多", headers=_PRIVATE_HEADERS)
            total_uncompressed = sum(max(0, int(info.file_size)) for info in infos)
            if total_uncompressed > 50 * 1024 * 1024:
                raise HTTPException(413, "GitHub Actions Artifact 解压后体积超出安全限制", headers=_PRIVATE_HEADERS)
            safe_infos: dict[str, zipfile.ZipInfo] = {}
            for info in infos[:500]:
                name = str(info.filename or "")
                if (info.is_dir() or not name or len(name) > 500 or "\\" in name
                        or "\x00" in name or "//" in name):
                    continue
                member = PurePosixPath(name)
                if (member.is_absolute() or any(part in {"", ".", ".."} for part in member.parts)
                        or (member.parts and member.parts[0].endswith(":"))):
                    continue
                mode = (int(info.external_attr) >> 16) & 0o170000
                if stat.S_ISLNK(mode) or (int(info.flag_bits) & 0x1):
                    continue
                safe_infos.setdefault(name, info)
            if file_path is None:
                if offset != 0:
                    raise HTTPException(422, "Artifact manifest offset must be zero", headers=_PRIVATE_HEADERS)
                rows = []
                for name, info in list(safe_infos.items())[:200]:
                    suffix = PurePosixPath(name).suffix.lower()
                    rows.append({
                        "path": name,
                        "size_bytes": int(info.file_size),
                        "compressed_bytes": int(info.compress_size),
                        "text_candidate": int(info.file_size) <= 2 * 1024 * 1024 and suffix not in {
                            ".7z", ".avi", ".bmp", ".class", ".dll", ".dylib", ".exe", ".gif",
                            ".gz", ".ico", ".jar", ".jpeg", ".jpg", ".mp3", ".mp4", ".pdf",
                            ".png", ".so", ".tar", ".wasm", ".webp", ".zip",
                        },
                    })
                return {
                    "repository": repository, "run_id": run_id, "artifact_id": artifact_id,
                    "files": rows, "file_count": len(safe_infos),
                    "files_truncated": len(safe_infos) > len(rows) or len(infos) > 500,
                    "downloaded_bytes": len(archive_bytes),
                    "uncompressed_bytes": total_uncompressed,
                }
            safe_path, _ = _github_file_path(file_path)
            info = safe_infos.get(safe_path)
            if info is None:
                raise HTTPException(404, "Artifact 内不存在指定文件", headers=_PRIVATE_HEADERS)
            if int(info.file_size) > 2 * 1024 * 1024:
                return {
                    "repository": repository, "run_id": run_id, "artifact_id": artifact_id,
                    "file_path": safe_path, "size_bytes": int(info.file_size),
                    "text_available": False, "reason": "file_too_large_for_text_preview",
                }
            raw = archive.read(info)
            if b"\x00" in raw:
                return {
                    "repository": repository, "run_id": run_id, "artifact_id": artifact_id,
                    "file_path": safe_path, "size_bytes": len(raw),
                    "text_available": False, "reason": "binary_file",
                }
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                return {
                    "repository": repository, "run_id": run_id, "artifact_id": artifact_id,
                    "file_path": safe_path, "size_bytes": len(raw),
                    "text_available": False, "reason": "non_utf8_file",
                }
            text = _github_artifact_redact(text)
            bounded_length = min(len(text), 300_000)
            if type(offset) is not int or not 0 <= offset <= bounded_length:
                raise HTTPException(422, "Artifact text offset is outside the readable range", headers=_PRIVATE_HEADERS)
            chunk = text[offset:min(offset + 24_000, bounded_length)]
            next_offset = offset + len(chunk)
            has_more = next_offset < bounded_length
            return {
                "repository": repository, "run_id": run_id, "artifact_id": artifact_id,
                "file_path": safe_path, "size_bytes": len(raw), "text_available": True,
                "text": chunk, "pagination": {
                    "offset": offset, "next_offset": next_offset if has_more else None,
                    "has_more": has_more, "total_chars": len(text),
                    "content_truncated": len(text) > bounded_length,
                },
            }
    except HTTPException:
        raise
    except (zipfile.BadZipFile, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(502, "GitHub Actions Artifact 不是有效或可读取的 ZIP 文件", headers=_PRIVATE_HEADERS) from exc


def _github_offset(value: Any) -> int:
    if value is None:
        return 0
    if type(value) is not int or not 0 <= value <= 300_000:
        raise HTTPException(422, "offset must be an integer between 0 and 300000", headers=_PRIVATE_HEADERS)
    return value


def _github_page(value: Any) -> int:
    if value is None:
        return 1
    if type(value) is not int or not 1 <= value <= 100:
        raise HTTPException(422, "page must be an integer between 1 and 100", headers=_PRIVATE_HEADERS)
    return value


def _github_manifest_dependencies(path: str, source: str) -> tuple[str, list[str]]:
    """Extract package identity and direct dependencies from a bounded root manifest."""
    if not path or not source:
        return "", []
    name = path.rsplit("/", 1)[-1].lower()
    dependencies: set[str] = set()
    package_name = ""
    if name in {"package.json", "composer.json"}:
        try:
            document = json.loads(source)
        except (TypeError, ValueError):
            document = {}
        if isinstance(document, dict):
            package_name = str(document.get("name") or "")[:120]
            sections = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")
            if name == "composer.json":
                sections = ("require", "require-dev")
            for section in sections:
                values = document.get(section)
                if isinstance(values, dict):
                    dependencies.update(str(key) for key in values if isinstance(key, str))
    elif name in {"requirements.txt", "requirements-dev.txt"}:
        for line in source.splitlines():
            match = re.match(r"^\s*([A-Za-z0-9_.-]+)", line)
            if match and not line.lstrip().startswith(("#", "-")):
                dependencies.add(match.group(1))
    elif name == "pyproject.toml":
        match = re.search(r"""(?im)^\s*name\s*=\s*['"]([^'"]+)['"]""", source)
        package_name = match.group(1)[:120] if match else ""
        for line in source.splitlines():
            match = re.match(r"""^\s*['"]?([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?['"]?\s*(?:[<>=!~;]|$)""", line)
            if match and match.group(1).lower() not in {"name", "version", "python", "requires-python"}:
                dependencies.add(match.group(1))
    elif name == "go.mod":
        match = re.search(r"(?m)^\s*module\s+(\S+)", source)
        package_name = match.group(1).rstrip("/").split("/")[-1][:120] if match else ""
        dependencies.update(re.findall(r"(?m)^\s*([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+)\s+v[0-9]", source))
    elif name == "cargo.toml":
        match = re.search(r"""(?im)^\s*name\s*=\s*['"]([^'"]+)['"]""", source)
        package_name = match.group(1)[:120] if match else ""
        in_dependencies = False
        for line in source.splitlines():
            section = re.match(r"^\s*\[([^\]]+)\]", line)
            if section:
                in_dependencies = section.group(1).lower() in {"dependencies", "dev-dependencies", "build-dependencies"}
                continue
            if in_dependencies:
                dependency = re.match(r"^\s*([A-Za-z0-9_-]+)\s*=", line)
                if dependency:
                    dependencies.add(dependency.group(1))
    elif name == "pom.xml":
        artifacts = re.findall(r"<artifactId>\s*([^<]+)\s*</artifactId>", source, re.I)
        package_name = artifacts[0].strip()[:120] if artifacts else ""
        dependencies.update(value.strip() for value in artifacts[1:] if value.strip())
    elif name in {"build.gradle", "build.gradle.kts"}:
        group = re.search(r"""(?im)^\s*group\s*=\s*['"]?([^'"\s]+)""", source)
        package_name = group.group(1).split(".")[-1][:120] if group else ""
        dependencies.update(re.findall(
            r"""(?im)^\s*(?:implementation|api|testImplementation|compileOnly|runtimeOnly)\s*(?:\(?\s*)?['"]([^'"]+)['"]""",
            source,
        ))
    elif name == "gemfile":
        dependencies.update(re.findall(r"""(?im)^\s*gem\s+['"]([^'"]+)['"]""", source))
    elif name == "pubspec.yaml":
        match = re.search(r"""(?im)^name:\s*['"]?([A-Za-z0-9_.-]+)""", source)
        package_name = match.group(1)[:120] if match else ""
        in_dependencies = False
        for line in source.splitlines():
            if re.match(r"^(dependencies|dev_dependencies):\s*$", line):
                in_dependencies = True
                continue
            if line and not line[0].isspace() and line.rstrip().endswith(":"):
                in_dependencies = False
            if in_dependencies:
                dependency = re.match(r"^\s{2}([A-Za-z0-9_-]+)\s*:", line)
                if dependency:
                    dependencies.add(dependency.group(1))
    elif name.endswith(".csproj"):
        match = re.search(r"<AssemblyName>\s*([^<]+)\s*</AssemblyName>", source, re.I)
        package_name = match.group(1).strip()[:120] if match else ""
        dependencies.update(re.findall(r"""<PackageReference[^>]+Include=['"]([^'"]+)['"]""", source, re.I))
    return package_name, sorted({value.strip() for value in dependencies if value and value.strip()})[:12]


def _github_project_profile(
    description: str, readme: str, language: str, dependencies: list[str], root_names: list[str],
) -> tuple[str, list[str], list[str]]:
    """Infer a conservative project category and stack from repository evidence."""
    dep_lower = {value.lower() for value in dependencies}
    root_lower = {value.lower() for value in root_names}
    evidence = (description + " " + readme[:5000] + " " + " ".join(root_names)).lower()
    framework_rules = (
        ({"next", "next.js"}, "Next.js"), ({"react"}, "React"), ({"vue"}, "Vue"),
        ({"svelte"}, "Svelte"), ({"@angular/core", "angular"}, "Angular"),
        ({"vite"}, "Vite"), ({"express"}, "Express"), ({"@nestjs/core", "nestjs"}, "NestJS"),
        ({"fastapi"}, "FastAPI"), ({"django"}, "Django"), ({"flask"}, "Flask"),
        ({"spring-boot-starter-web"}, "Spring Boot"), ({"laravel/framework"}, "Laravel"),
        ({"pytorch", "torch"}, "PyTorch"), ({"tensorflow"}, "TensorFlow"),
        ({"transformers"}, "Hugging Face Transformers"), ({"langchain"}, "LangChain"),
        ({"numpy"}, "NumPy"), ({"pandas"}, "Pandas"), ({"electron"}, "Electron"),
        ({"tauri"}, "Tauri"), ({"react-native"}, "React Native"),
    )
    frameworks = [
        label for names, label in framework_rules
        if dep_lower.intersection(names) or any(name in evidence for name in names if len(name) > 3)
    ]
    if "dockerfile" in root_lower or "docker-compose.yml" in root_lower or "compose.yaml" in root_lower:
        frameworks.append("Docker")
    if any(word in evidence for word in ("unity", "unreal engine", "godot", "game project", "游戏")):
        project_type = "游戏项目"
    elif any(word in evidence for word in ("react native", "flutter", "android app", "ios app", "mobile application", "移动应用")):
        project_type = "移动应用"
    elif dep_lower.intersection({"pytorch", "torch", "tensorflow", "transformers", "langchain", "scikit-learn"}) or any(
        word in evidence for word in ("machine learning", "artificial intelligence", "llm", "机器学习", "人工智能")
    ):
        project_type = "AI / 数据 / 机器学习"
    elif dep_lower.intersection({"next", "react", "vue", "svelte", "vite", "@angular/core"}) or any(
        word in evidence for word in ("frontend", "front-end", "web app", "website", "前端", "网页")
    ):
        project_type = "Web 前端 / 全栈应用"
    elif dep_lower.intersection({"fastapi", "django", "flask", "express", "@nestjs/core", "spring-boot-starter-web", "laravel/framework"}) or any(
        word in evidence for word in ("backend", "back-end", "rest api", "api service", "后端", "接口服务")
    ):
        project_type = "后端 / API 服务"
    elif any(word in evidence for word in ("automation", "workflow", "bot", "crawler", "scraper", "agent", "自动化", "机器人")):
        project_type = "自动化 / Agent / 机器人"
    elif any(word in evidence for word in ("command line", " cli ", "developer tool", "命令行", "开发工具")):
        project_type = "CLI / 开发工具"
    elif any(word in evidence for word in ("sdk", "library", "framework", "package", "软件开发包", "组件库")):
        project_type = "SDK / 共享库"
    elif any(word in evidence for word in ("terraform", "kubernetes", "infrastructure", "devops", "基础设施")) or "dockerfile" in root_lower:
        project_type = "基础设施 / DevOps"
    elif any(word in evidence for word in ("documentation", "docs site", "文档站")):
        project_type = "文档 / 内容项目"
    else:
        project_type = "通用应用 / 工具（需进一步确认）"
    stack = ([language] if language else []) + frameworks
    return project_type, list(dict.fromkeys(frameworks))[:6], list(dict.fromkeys(stack))[:6]


async def _plugin_sleep(delay: float, result: Any = None) -> Any:
    """Local wait hook so tests can stub plugin delays without mutating asyncio globally."""
    await asyncio.sleep(delay)
    return result


async def _github_request_with_retry(client: Any, method: str, url: str, **kwargs: Any) -> Any:
    """Retry idempotent GitHub reads on transient transport and rate-limit responses."""
    request = getattr(client, method.lower(), None)
    if (not callable(request) or method.upper() not in {"GET", "POST"}
            or (method.upper() == "POST" and url != "https://api.github.com/graphql")):
        raise ValueError("unsupported GitHub read request method")
    for attempt in range(3):
        try:
            response = await request(url, **kwargs)
        except (httpx.TimeoutException, httpx.TransportError):
            if attempt >= 2:
                raise
            await _plugin_sleep(0.2 * (attempt + 1))
            continue
        status = getattr(response, "status_code", 0)
        headers = getattr(response, "headers", {}) or {}
        retryable = status in {429, 500, 502, 503, 504}
        primary_rate_limit = False
        if status == 403:
            try:
                message = str(response.json().get("message") or "").lower()
            except (ValueError, AttributeError):
                message = ""
            primary_rate_limit = str(headers.get("X-RateLimit-Remaining") or "") == "0"
            retryable = (primary_rate_limit or bool(headers.get("Retry-After"))
                         or "rate limit" in message or "secondary rate limit" in message
                         or "abuse detection" in message)
        if not retryable or attempt >= 2:
            return response
        retry_after = headers.get("Retry-After")
        delay = 0.2 * (attempt + 1)
        requested_delay = None
        if isinstance(retry_after, str) and retry_after.strip():
            value = retry_after.strip()
            if value.isdigit():
                requested_delay = float(value)
            else:
                try:
                    retry_at = parsedate_to_datetime(value)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    requested_delay = max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    requested_delay = None
        if requested_delay is None and primary_rate_limit:
            reset = headers.get("X-RateLimit-Reset")
            if isinstance(reset, str) and reset.isdigit():
                requested_delay = max(0.0, float(reset) - time.time())
        if requested_delay is not None:
            if requested_delay > 2:
                return response
            delay = max(delay, requested_delay)
        await _plugin_sleep(delay)
    return response


def _safe_retry_after_header(headers: Any) -> dict[str, str]:
    """Preserve only a bounded numeric Retry-After value across durable tool replay."""
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return {}
    value = getter("Retry-After")
    if not isinstance(value, str):
        return {}
    value = value.strip()
    if not value.isdigit():
        return {}
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError):
        return {}
    if not 0 <= seconds <= 3600:
        return {}
    return {"Retry-After": str(seconds)}


def _github_linked_issue_numbers(value: Any) -> list[int]:
    if not isinstance(value, str):
        return []
    numbers: list[int] = []
    seen: set[int] = set()
    for match in re.finditer(r"(?<![A-Za-z0-9_/])#([1-9][0-9]{0,9})\b", value):
        number = int(match.group(1))
        if number not in seen and number <= 2_147_483_647:
            seen.add(number)
            numbers.append(number)
        if len(numbers) >= 30:
            break
    return numbers


def _github_has_more(response: Any) -> bool:
    link_header = str(getattr(response, "headers", {}).get("Link") or "")
    return bool(re.search(r'\brel\s*=\s*"?next"?', link_header, re.IGNORECASE))


PROVIDERS: dict[str, dict[str, Any]] = {
    "github": {
        "name": "GitHub",
        "description": "读取当前授权账户可访问的仓库、Issues、Pull Requests、Review Threads、分支、提交、文件与 Actions；在用户明确授权写入且目标仓库授予 push 权限时，可创建/更新/删除文件、创建分支与 PR、合并 PR。所有写入均受 OAuth scope、仓库权限、分支保护和 GitHub Rulesets 限制。",
        "authorize_url": "https://github.com/login/oauth/authorize",
        "token_url": "https://github.com/login/oauth/access_token",
        "api_base": "https://api.github.com",
    },
    "gmail": {
        "name": "Gmail",
        "description": "搜索邮件并查看邮件摘要。仅开放读取操作。",
        "authorize_url": "https://accounts.google.com/o/oauth2/v2/auth",
        "token_url": "https://oauth2.googleapis.com/token",
        "api_base": "https://gmail.googleapis.com/gmail/v1",
    },
    "slack": {
        "name": "Slack",
        "description": "搜索工作区消息并读取会话线程。使用用户 OAuth 只读权限，不发送消息、不修改工作区。",
        "authorize_url": "https://slack.com/oauth/v2/authorize",
        "token_url": "https://slack.com/api/oauth.v2.user.access",
        "api_base": "https://slack.com/api",
    },
}


class PluginConnectionError(ValueError):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _scope_list(value: Any) -> list[str]:
    if isinstance(value, str):
        values = value.replace(",", " ").split()
    elif isinstance(value, (list, tuple, set)):
        values = [str(item) for item in value]
    else:
        values = []
    return sorted({item.strip() for item in values if item and len(item) <= 256})


def _github_scope_mismatch(private_repos: bool, granted_scopes: Any) -> str:
    """Report missing private-repository authorization without blocking public access."""
    scopes = set(_scope_list(granted_scopes))
    if private_repos and "repo" not in scopes:
        return "upgrade"
    return ""


def _github_write_scope_available(private_repos: bool, granted_scopes: Any) -> bool:
    """Both public_repo and repo authorize public-repository writes."""
    scopes = set(_scope_list(granted_scopes))
    return bool({"public_repo", "repo"} & scopes)


class PluginOAuthStore:
    """Private SQLite store for provider config, one-time OAuth state and user tokens."""

    def __init__(self, data_dir: Path | str) -> None:
        root = Path(data_dir)
        root.mkdir(parents=True, exist_ok=True)
        self.path = root / "plugin_oauth_v1.sqlite3"
        self.lock = threading.RLock()
        self.cipher = _fernet(load_or_create_data_secret(root))
        if self.cipher is None:
            raise RuntimeError("Plugin credential encryption is unavailable")
        secure_private_sqlite_files(self.path, create_database=True)
        self.db = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=10000")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS plugin_providers (
              provider_id TEXT PRIMARY KEY,
              enabled INTEGER NOT NULL,
              client_id TEXT NOT NULL,
              client_secret_cipher TEXT NOT NULL,
              private_repos INTEGER NOT NULL DEFAULT 0,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS plugin_oauth_states (
              state_hash TEXT PRIMARY KEY,
              provider_id TEXT NOT NULL,
              user_id TEXT NOT NULL,
              verifier_cipher TEXT NOT NULL,
              expires_at INTEGER NOT NULL,
              created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS plugin_oauth_states_expiry
              ON plugin_oauth_states(expires_at);
            CREATE TABLE IF NOT EXISTS plugin_user_connections (
              user_id TEXT NOT NULL,
              provider_id TEXT NOT NULL,
              provider_subject TEXT NOT NULL,
              account_label TEXT NOT NULL,
              access_token_cipher TEXT NOT NULL,
              refresh_token_cipher TEXT NOT NULL DEFAULT '',
              refresh_status TEXT NOT NULL DEFAULT 'ready',
              scopes_json TEXT NOT NULL,
              expires_at INTEGER,
              created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL,
              PRIMARY KEY(user_id, provider_id)
            );
        """)
        columns = {
            str(row["name"])
            for row in self.db.execute("PRAGMA table_info(plugin_user_connections)").fetchall()
        }
        if "refresh_status" not in columns:
            self.db.execute(
                "ALTER TABLE plugin_user_connections "
                "ADD COLUMN refresh_status TEXT NOT NULL DEFAULT 'ready'"
            )
        # A process that stopped after sending a rotating refresh token but
        # before persisting the replacement pair must never replay that token.
        self.db.execute(
            "UPDATE plugin_user_connections SET refresh_status='unknown' "
            "WHERE refresh_status='refreshing'"
        )
        self.db.commit()
        secure_private_sqlite_files(self.path)

    def _encrypt(self, value: str) -> str:
        return self.cipher.encrypt(str(value).encode("utf-8")).decode("ascii") if value else ""

    def _decrypt(self, value: str) -> str:
        if not value:
            return ""
        return self.cipher.decrypt(str(value).encode("ascii")).decode("utf-8")

    def provider(self, provider_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM plugin_providers WHERE provider_id=?", (provider_id,)
            ).fetchone()
        if row is None:
            return None
        return {
            "provider_id": row["provider_id"],
            "enabled": bool(row["enabled"]),
            "client_id": row["client_id"],
            "client_secret": self._decrypt(row["client_secret_cipher"]),
            "private_repos": bool(row["private_repos"]),
            "updated_at": row["updated_at"],
        }

    def save_provider(
        self, provider_id: str, *, enabled: bool, client_id: str,
        client_secret: str, private_repos: bool = False,
    ) -> dict[str, Any]:
        if provider_id not in PROVIDERS:
            raise PluginConnectionError("Unsupported plugin provider")
        previous = self.provider(provider_id) or {}
        requested_client_id = str(client_id or "").strip()
        requested_secret = str(client_secret or "").strip()
        if (
            requested_client_id and requested_client_id != str(previous.get("client_id") or "")
            and not requested_secret
        ):
            raise PluginConnectionError("更换 OAuth Client ID 时必须同时填写新的 Client Secret")
        client_id = requested_client_id or str(previous.get("client_id") or "").strip()
        client_secret = requested_secret or str(previous.get("client_secret") or "").strip()
        if len(client_id) > 256 or len(client_secret) > 2048:
            raise PluginConnectionError("OAuth credentials exceed the allowed length")
        if enabled and (not client_id or not client_secret):
            raise PluginConnectionError("启用插件前必须配置 OAuth Client ID 和 Client Secret")
        if provider_id == "gmail":
            private_repos = False
        now = _now_iso()
        with self.lock:
            with self.db:
                self.db.execute("""
                    INSERT INTO plugin_providers
                      (provider_id, enabled, client_id, client_secret_cipher, private_repos, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(provider_id) DO UPDATE SET
                      enabled=excluded.enabled, client_id=excluded.client_id,
                      client_secret_cipher=excluded.client_secret_cipher,
                      private_repos=excluded.private_repos, updated_at=excluded.updated_at
                """, (
                    provider_id, int(bool(enabled)), client_id, self._encrypt(client_secret),
                    int(bool(private_repos)), now,
                ))
            secure_private_sqlite_files(self.path)
        return self.provider(provider_id) or {}

    def public_provider(self, provider_id: str, redirect_uri: str) -> dict[str, Any]:
        spec = PROVIDERS[provider_id]
        config = self.provider(provider_id) or {}
        if provider_id == "github":
            scopes = ["read:user", "repo"] if config.get("private_repos") else ["read:user"]
        elif provider_id == "slack":
            scopes = list(_SLACK_USER_SCOPES)
        else:
            scopes = ["openid", "email", "profile", "https://www.googleapis.com/auth/gmail.readonly"]
        return {
            "id": provider_id,
            "name": spec["name"],
            "description": spec["description"],
            "enabled": bool(config.get("enabled")),
            "configured": bool(config.get("client_id") and config.get("client_secret")),
            "client_id": str(config.get("client_id") or ""),
            "client_secret_configured": bool(config.get("client_secret")),
            "private_repos": bool(config.get("private_repos")),
            "redirect_uri": redirect_uri,
            "scopes": scopes,
        }

    def public_catalog(self) -> list[dict[str, Any]]:
        rows = []
        for provider_id, spec in PROVIDERS.items():
            config = self.provider(provider_id) or {}
            if not config.get("enabled") or not config.get("client_id") or not config.get("client_secret"):
                continue
            rows.append({
                "id": provider_id, "name": spec["name"],
                "description": spec["description"], "enabled": True,
            })
        return rows

    def create_state(self, provider_id: str, user_id: str, verifier: str) -> str:
        state = secrets.token_urlsafe(32)
        state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
        now = int(time.time())
        with self.lock:
            with self.db:
                self.db.execute(
                    "DELETE FROM plugin_oauth_states WHERE expires_at < ?", (now,)
                )
                self.db.execute("""
                    INSERT INTO plugin_oauth_states
                      (state_hash, provider_id, user_id, verifier_cipher, expires_at, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    state_hash, provider_id, user_id, self._encrypt(verifier),
                    now + 600, _now_iso(),
                ))
            secure_private_sqlite_files(self.path)
        return state

    def consume_state(self, state: str, provider_id: str, user_id: str) -> str | None:
        if not state or len(state) > 256:
            return None
        state_hash = hashlib.sha256(state.encode("utf-8")).hexdigest()
        now = int(time.time())
        with self.lock:
            with self.db:
                row = self.db.execute(
                    "SELECT * FROM plugin_oauth_states WHERE state_hash=?", (state_hash,)
                ).fetchone()
                self.db.execute(
                    "DELETE FROM plugin_oauth_states WHERE state_hash=?", (state_hash,)
                )
            secure_private_sqlite_files(self.path)
        if (
            row is None or row["provider_id"] != provider_id
            or row["user_id"] != user_id or int(row["expires_at"]) < now
        ):
            return None
        return self._decrypt(row["verifier_cipher"])

    def save_connection(
        self, user_id: str, provider_id: str, provider_subject: str,
        account_label: str, access_token: str, refresh_token: str | None,
        scopes: list[str], expires_at: int | None,
    ) -> None:
        if provider_id not in PROVIDERS or not user_id or not access_token:
            raise PluginConnectionError("Invalid plugin connection")
        # GitHub refresh tokens are single-use and rotate on every successful
        # refresh. A new OAuth authorization must not inherit an old token
        # whose consumption outcome was uncertain. Google/Slack retain their
        # existing refresh token when their provider omits a replacement.
        existing = self.connection(user_id, provider_id)
        existing_refresh = (
            str((existing or {}).get("refresh_token") or "")
            if existing and str(existing.get("refresh_status") or "ready") == "ready"
            and provider_id != "github" else ""
        )
        refresh = str(refresh_token or existing_refresh or "")
        now = _now_iso()
        with self.lock:
            with self.db:
                self.db.execute("""
                    INSERT INTO plugin_user_connections
                      (user_id, provider_id, provider_subject, account_label,
                       access_token_cipher, refresh_token_cipher, scopes_json,
                       expires_at, created_at, updated_at, refresh_status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready')
                    ON CONFLICT(user_id, provider_id) DO UPDATE SET
                      provider_subject=excluded.provider_subject,
                      account_label=excluded.account_label,
                      access_token_cipher=excluded.access_token_cipher,
                      refresh_token_cipher=excluded.refresh_token_cipher,
                      scopes_json=excluded.scopes_json,
                      expires_at=excluded.expires_at,
                      created_at=excluded.created_at,
                      updated_at=excluded.updated_at,
                      refresh_status='ready'
                """, (
                    user_id, provider_id, str(provider_subject)[:256],
                    str(account_label)[:256], self._encrypt(access_token),
                    self._encrypt(refresh), json.dumps(_scope_list(scopes)),
                    expires_at, now, now,
                ))
            secure_private_sqlite_files(self.path)

    def connection(self, user_id: str, provider_id: str) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute("""
                SELECT * FROM plugin_user_connections
                WHERE user_id=? AND provider_id=?
            """, (user_id, provider_id)).fetchone()
        if row is None:
            return None
        try:
            scopes = json.loads(row["scopes_json"])
        except (TypeError, ValueError):
            scopes = []
        return {
            "user_id": row["user_id"], "provider_id": row["provider_id"],
            "provider_subject": row["provider_subject"], "account_label": row["account_label"],
            "access_token": self._decrypt(row["access_token_cipher"]),
            "refresh_token": self._decrypt(row["refresh_token_cipher"]),
            "refresh_status": str(row["refresh_status"] or "ready"),
            "scopes": _scope_list(scopes), "expires_at": row["expires_at"],
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def begin_refresh(
        self, user_id: str, provider_id: str, expected_refresh_token: str,
    ) -> str:
        """Durably claim one rotating refresh token before making the remote POST."""
        with self.lock:
            row = self.db.execute("""
                SELECT refresh_token_cipher, refresh_status
                FROM plugin_user_connections
                WHERE user_id=? AND provider_id=?
            """, (user_id, provider_id)).fetchone()
            if row is None:
                return "missing"
            current_refresh = self._decrypt(row["refresh_token_cipher"])
            if current_refresh != str(expected_refresh_token or ""):
                return "changed"
            status = str(row["refresh_status"] or "ready")
            if status != "ready":
                return status
            with self.db:
                self.db.execute("""
                    UPDATE plugin_user_connections
                    SET refresh_status='refreshing', updated_at=?
                    WHERE user_id=? AND provider_id=? AND refresh_status='ready'
                """, (_now_iso(), user_id, provider_id))
            secure_private_sqlite_files(self.path)
        return "claimed"

    def mark_refresh_unknown(
        self, user_id: str, provider_id: str, expected_refresh_token: str,
    ) -> bool:
        """Quarantine the exact refresh token after an ambiguous remote outcome."""
        with self.lock:
            row = self.db.execute("""
                SELECT refresh_token_cipher, refresh_status
                FROM plugin_user_connections
                WHERE user_id=? AND provider_id=?
            """, (user_id, provider_id)).fetchone()
            if row is None or self._decrypt(row["refresh_token_cipher"]) != str(expected_refresh_token or ""):
                return False
            status = str(row["refresh_status"] or "ready")
            if status == "unknown":
                return True
            if status != "refreshing":
                return False
            with self.db:
                self.db.execute("""
                    UPDATE plugin_user_connections
                    SET refresh_status='unknown', updated_at=?
                    WHERE user_id=? AND provider_id=? AND refresh_status='refreshing'
                """, (_now_iso(), user_id, provider_id))
            secure_private_sqlite_files(self.path)
        return True

    def mark_refresh_invalid(
        self, user_id: str, provider_id: str, expected_refresh_token: str,
    ) -> bool:
        """Persist a definite provider rejection without deleting account identity."""
        with self.lock:
            row = self.db.execute("""
                SELECT refresh_token_cipher, refresh_status
                FROM plugin_user_connections
                WHERE user_id=? AND provider_id=?
            """, (user_id, provider_id)).fetchone()
            if row is None or self._decrypt(row["refresh_token_cipher"]) != str(expected_refresh_token or ""):
                return False
            status = str(row["refresh_status"] or "ready")
            if status == "invalid":
                return True
            if status not in {"ready", "refreshing"}:
                return False
            with self.db:
                self.db.execute("""
                    UPDATE plugin_user_connections
                    SET refresh_status='invalid', updated_at=?
                    WHERE user_id=? AND provider_id=? AND refresh_status=?
                """, (_now_iso(), user_id, provider_id, status))
            secure_private_sqlite_files(self.path)
        return True

    def reset_refresh_attempt(
        self, user_id: str, provider_id: str, expected_refresh_token: str,
    ) -> bool:
        """Release a refresh claim only when the provider connection was not consumed."""
        with self.lock:
            row = self.db.execute("""
                SELECT refresh_token_cipher, refresh_status
                FROM plugin_user_connections
                WHERE user_id=? AND provider_id=?
            """, (user_id, provider_id)).fetchone()
            if row is None or self._decrypt(row["refresh_token_cipher"]) != str(expected_refresh_token or ""):
                return False
            if str(row["refresh_status"] or "ready") != "refreshing":
                return False
            with self.db:
                self.db.execute("""
                    UPDATE plugin_user_connections
                    SET refresh_status='ready', updated_at=?
                    WHERE user_id=? AND provider_id=? AND refresh_status='refreshing'
                """, (_now_iso(), user_id, provider_id))
            secure_private_sqlite_files(self.path)
        return True

    def update_access_token(
        self, user_id: str, provider_id: str, access_token: str,
        refresh_token: str | None, expires_at: int | None,
        *, expected_refresh_token: str | None = None,
    ) -> bool:
        with self.lock:
            row = self.db.execute("""
                SELECT refresh_token_cipher, refresh_status
                FROM plugin_user_connections
                WHERE user_id=? AND provider_id=?
            """, (user_id, provider_id)).fetchone()
            if row is None:
                raise PluginConnectionError("Plugin account is not connected")
            current_refresh = self._decrypt(row["refresh_token_cipher"])
            current_status = str(row["refresh_status"] or "ready")
            if expected_refresh_token is not None and (
                current_refresh != expected_refresh_token or current_status != "refreshing"
            ):
                return False
            # GitHub invalidates the previous refresh token on successful
            # rotation. Never preserve it when a replacement is omitted.
            refresh = (
                str(refresh_token or "")
                if provider_id == "github"
                else str(refresh_token or current_refresh or "")
            )
            with self.db:
                self.db.execute("""
                    UPDATE plugin_user_connections
                    SET access_token_cipher=?, refresh_token_cipher=?, expires_at=?,
                        refresh_status='ready', updated_at=?
                    WHERE user_id=? AND provider_id=?
                """, (
                    self._encrypt(access_token), self._encrypt(refresh), expires_at,
                    _now_iso(), user_id, provider_id,
                ))
            secure_private_sqlite_files(self.path)
        return True

    def list_connections(self, user_id: str) -> dict[str, dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT provider_id FROM plugin_user_connections WHERE user_id=?",
                (user_id,),
            ).fetchall()
        return {
            str(row["provider_id"]): self.connection(user_id, str(row["provider_id"]))
            for row in rows
        }

    def disconnect(self, user_id: str, provider_id: str) -> None:
        with self.lock:
            with self.db:
                self.db.execute(
                    "DELETE FROM plugin_user_connections WHERE user_id=? AND provider_id=?",
                    (user_id, provider_id),
                )
            secure_private_sqlite_files(self.path)

    def close(self) -> None:
        self.db.close()


def _gmail_body_text(payload: Any) -> str:
    """Decode only text/plain or text/html message parts; never fetch attachments."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def collect(part: Any) -> None:
        if not isinstance(part, dict):
            return
        mime = str(part.get("mimeType") or "").lower()
        body = part.get("body") or {}
        encoded = body.get("data") if isinstance(body, dict) else None
        if encoded and mime in {"text/plain", "text/html"}:
            try:
                encoded_text = str(encoded)
                padded = encoded_text + ("=" * (-len(encoded_text) % 4))
                decoded = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", "replace")
            except (ValueError, UnicodeError):
                decoded = ""
            if decoded:
                if mime == "text/plain":
                    plain_parts.append(decoded)
                else:
                    html_parts.append(decoded)
        for child in part.get("parts") or []:
            collect(child)

    collect(payload)
    if plain_parts:
        return "\n\n".join(plain_parts)[:20000]
    if html_parts:
        cleaned = "\n".join(html_parts)
        cleaned = re.sub(r"(?is)<(script|style)\b[^>]*>.*?</\1>", " ", cleaned)
        cleaned = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6])\s*>", "\n", cleaned)
        cleaned = re.sub(r"<[^>]+>", " ", cleaned)
        cleaned = html.unescape(cleaned)
        cleaned = re.sub(r"[ \t]+", " ", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()[:20000]
    return ""


def plugin_connection_binding(store, user_id: str, provider_id: str) -> str | None:
    if store is None:
        return None
    config = store.provider(provider_id)
    connection = store.connection(user_id,provider_id)
    if not config or not config.get("enabled") or not connection:
        return None
    subject = str(connection.get("provider_subject") or "")
    if not subject:
        return None
    # Bind durable results to the effective GitHub private-repository policy.
    # A policy change invalidates cached results but does not disable public tools.
    private_policy = bool(config.get("private_repos")) if provider_id == "github" else None
    return hashlib.sha256(json.dumps([
        provider_id, subject, connection.get("created_at"),
        sorted(connection.get("scopes") or []), private_policy,
    ],separators=(",",":")).encode()).hexdigest()


def install_plugin_connections_v1(app: FastAPI) -> FastAPI:
    if getattr(app.state, "plugin_connections_v1_installed", False):
        return app
    store = PluginOAuthStore(app.state.settings.data_dir)
    app.state.plugin_oauth_store = store
    token_refresh_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def current_user(request: Request) -> dict[str, Any]:
        accounts = getattr(request.app.state, "user_accounts", None)
        user = accounts.authenticate(request.cookies.get(USER_SESSION_COOKIE)) if accounts else None
        if not user:
            raise HTTPException(401, "请先登录账户", headers=_PRIVATE_HEADERS)
        expected_owner = request.headers.get("X-Chat2API-User-ID")
        if expected_owner is not None and expected_owner != str(user["user_id"]):
            raise HTTPException(409, "Web Chat 账户已切换，请刷新页面", headers=_PRIVATE_HEADERS)
        if user.get("is_guest"):
            raise HTTPException(403, "游客账户暂不支持连接外部插件", headers=_PRIVATE_HEADERS)
        from .web_chat_identity_v1 import web_chat_session_policy_allows
        if not web_chat_session_policy_allows(request.app, user):
            raise HTTPException(403, "Web Chat 当前不可用", headers=_PRIVATE_HEADERS)
        return user

    def admin_actor(request: Request) -> str:
        sessions = getattr(request.app.state, "admin_sessions", None)
        token = request.cookies.get(SESSION_COOKIE)
        if sessions is None or not sessions.authenticate(token):
            raise HTTPException(401, "Administrator login required")
        identity = getattr(sessions, "identity", None)
        username = identity(token) if callable(identity) else app.state.settings.admin_username
        return str(username or app.state.settings.admin_username)

    def callback_uri(request: Request, provider_id: str) -> str:
        control = getattr(request.app.state, "control_plane", None)
        configured = control.public_client().get("client_domain") if control is not None else ""
        base = str(configured or request.base_url).strip()
        if base and not base.startswith(("https://", "http://")):
            base = "https://" + base
        parsed = urlsplit(base)
        if (
            parsed.scheme not in {"https", "http"} or not parsed.netloc
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or (parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "testserver"})
        ):
            raise HTTPException(503, "请先在客户端配置中设置有效的 HTTPS 客户端域名")
        return f"{parsed.scheme}://{parsed.netloc}/api/user/plugins/oauth/{provider_id}/callback"

    def public_provider(request: Request, provider_id: str) -> dict[str, Any]:
        return store.public_provider(provider_id, callback_uri(request, provider_id))

    @app.get("/api/admin/plugins/providers")
    async def admin_plugin_providers(request: Request) -> dict[str, Any]:
        admin_actor(request)
        return {
            "data": [public_provider(request, provider_id) for provider_id in PROVIDERS],
        }

    @app.put("/api/admin/plugins/providers/{provider_id}")
    async def update_admin_plugin_provider(provider_id: str, request: Request) -> dict[str, Any]:
        actor = admin_actor(request)
        if not same_origin_admin_request(request):
            raise HTTPException(403, "请求来源无效")
        if provider_id not in PROVIDERS:
            raise HTTPException(404, "Unknown plugin provider")
        try:
            payload = await request.json()
            if not isinstance(payload, dict):
                raise PluginConnectionError("Invalid provider configuration")
            enabled = payload.get("enabled", False)
            private_repos = payload.get("private_repos", False)
            if type(enabled) is not bool or type(private_repos) is not bool:
                raise PluginConnectionError("enabled and private_repos must be booleans")
        except (PluginConnectionError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        audit = getattr(app.state, "admin_audit", None)
        if audit is None:
            audit = AdminAuditStore(app.state.settings.data_dir)
            app.state.admin_audit = audit
        request_id = str(request.headers.get("x-request-id") or "")
        try:
            audit.append(
                actor=actor, action="plugin.provider.update_requested",
                target_type="plugin_provider", target_id=provider_id,
                details={"enabled": enabled, "private_repos": private_repos},
                request_id=request_id,
            )
        except AdminAuditError as exc:
            raise HTTPException(503, "Administrator audit unavailable; provider update denied") from exc
        try:
            saved = store.save_provider(
                provider_id, enabled=enabled,
                client_id=str(payload.get("client_id") or ""),
                client_secret=str(payload.get("client_secret") or ""),
                private_repos=private_repos,
            )
        except PluginConnectionError as exc:
            raise HTTPException(422, str(exc)) from exc
        audit_pending = False
        try:
            audit.append(
                actor=actor, action="plugin.provider.update_completed",
                target_type="plugin_provider", target_id=provider_id,
                details={"enabled": bool(saved.get("enabled")), "private_repos": bool(saved.get("private_repos"))},
                request_id=request_id,
            )
        except AdminAuditError:
            # The configuration is already committed. Preserve success and
            # expose the pending audit completion for the administrator.
            app.state.admin_audit_completion_pending = True
            audit_pending = True
        return {"provider": public_provider(request, provider_id), "audit_completion_pending": audit_pending}

    @app.get("/api/user/plugins")
    async def user_plugin_catalog(request: Request) -> JSONResponse:
        user = current_user(request)
        connections = store.list_connections(str(user["user_id"]))
        rows = []
        for provider_id in PROVIDERS:
            public = public_provider(request, provider_id)
            connection = connections.get(provider_id)
            public["connected"] = bool(connection)
            public["account_label"] = connection.get("account_label") if connection else ""
            public["scopes"] = connection.get("scopes") if connection else public["scopes"]
            public["connected_at"] = connection.get("created_at") if connection else None
            scope_transition = (
                _github_scope_mismatch(bool(public.get("private_repos")), connection.get("scopes"))
                if provider_id == "github" and connection else ""
            )
            # A private-scope mismatch must never disable public repository tools.
            public["reauthorization_required"] = False
            public["reauthorization_mode"] = ""
            public["reauthorization_reason"] = ""
            refresh_status = str(connection.get("refresh_status") or "ready") if connection else "ready"
            if connection and refresh_status in {"unknown", "invalid"}:
                public["reauthorization_required"] = True
                public["reauthorization_mode"] = (
                    "refresh_unknown" if refresh_status == "unknown" else "reconnect"
                )
                public["reauthorization_reason"] = (
                    f"{public['name']} OAuth 刷新令牌的消费结果暂不确定；"
                    "旧令牌已暂停复用，请重新连接账户。"
                    if refresh_status == "unknown"
                    else f"{public['name']} OAuth 授权已失效，请重新连接账户。"
                )
            if provider_id == "github":
                public["private_access_reauthorization_required"] = bool(
                    connection and scope_transition == "upgrade"
                )
                public["private_access_reauthorization_mode"] = scope_transition
                public["private_access_reauthorization_reason"] = (
                    "当前 OAuth 授权尚未包含 repo Scope；公开仓库功能仍可正常使用。"
                    if scope_transition == "upgrade" else ""
                )
                public["private_access_limited"] = not bool(public.get("private_repos"))
                public["write_authorization_required"] = bool(
                    connection and not _github_write_scope_available(
                        bool(public.get("private_repos")), connection.get("scopes"),
                    )
                )
                public["write_authorization_mode"] = (
                    "repo" if public.get("private_repos") else "public_repo"
                )
                public["write_authorization_url"] = (
                    "/api/user/plugins/oauth/github/start?access=write"
                    if public["write_authorization_required"] else ""
                )
            rows.append(public)
        return JSONResponse({"data": rows}, headers=_PRIVATE_HEADERS)

    @app.get("/api/user/plugins/oauth/{provider_id}/start")
    async def start_plugin_oauth(provider_id: str, request: Request) -> RedirectResponse:
        user = current_user(request)
        if provider_id not in PROVIDERS:
            raise HTTPException(404, "Unknown plugin provider")
        config = store.provider(provider_id)
        if not config or not config.get("enabled"):
            raise HTTPException(404, "插件尚未由管理员启用")
        uri = callback_uri(request, provider_id)
        verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()
        ).decode("ascii").rstrip("=")
        state = store.create_state(provider_id, str(user["user_id"]), verifier)
        spec = PROVIDERS[provider_id]
        if provider_id == "github":
            requested_access = str(request.query_params.get("access") or "").strip().lower()
            if requested_access not in {"", "write"}:
                raise HTTPException(422, "Unsupported GitHub OAuth access mode", headers=_PRIVATE_HEADERS)
            if config.get("private_repos"):
                scopes = ["read:user", "repo"]
            elif requested_access == "write":
                # Explicit user action: public_repo enables writes to public
                # repositories only; it never grants private repository access.
                scopes = ["read:user", "public_repo"]
            else:
                scopes = ["read:user"]
        elif provider_id == "slack":
            scopes = list(_SLACK_USER_SCOPES)
        else:
            scopes = ["openid", "email", "profile", "https://www.googleapis.com/auth/gmail.readonly"]
        params = {
            "client_id": config["client_id"], "redirect_uri": uri,
            "response_type": "code", "scope": " ".join(scopes),
            "state": state, "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if provider_id == "gmail":
            params.update({"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"})
        elif provider_id == "slack":
            # User-only OAuth: request no bot scopes and do not use bot credentials.
            params.pop("scope", None)
            params.pop("response_type", None)
            params.pop("code_challenge", None)
            params.pop("code_challenge_method", None)
            params["user_scope"] = ",".join(_SLACK_USER_SCOPES)
        return RedirectResponse(spec["authorize_url"] + "?" + urlencode(params), status_code=303, headers=_PRIVATE_HEADERS)

    async def exchange_oauth_code(
        provider_id: str, config: dict[str, Any], code: str,
        uri: str, verifier: str,
    ) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
        spec = PROVIDERS[provider_id]
        timeout = httpx.Timeout(15.0, connect=5.0)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            if provider_id == "slack":
                response = await client.post(
                    spec["token_url"],
                    data={
                        "client_id": config["client_id"], "client_secret": config["client_secret"],
                        "code": code, "redirect_uri": uri, "grant_type": "authorization_code",
                    },
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                token_payload = response.json()
                access_token = str(token_payload.get("access_token") or "")
                if token_payload.get("ok") is not True or not access_token:
                    raise PluginConnectionError("Slack OAuth token exchange failed")
                profile_response = await client.post(
                    spec["api_base"] + "/auth.test",
                    headers={"Authorization": "Bearer " + access_token},
                )
                profile_response.raise_for_status()
                profile = profile_response.json()
                if not isinstance(profile, dict) or profile.get("ok") is not True:
                    raise PluginConnectionError("Slack account identity lookup failed")
                authed_user = token_payload.get("authed_user") or {}
                team = token_payload.get("team") or {}
                team_id = str(profile.get("team_id") or team.get("id") or "")
                user_id = str(profile.get("user_id") or authed_user.get("id") or "")
                if not team_id or not user_id:
                    raise PluginConnectionError("Slack OAuth response did not identify the workspace user")
                expires_in = token_payload.get("expires_in")
                expires_at = int(time.time()) + max(60, int(expires_in)) if expires_in else None
                return (
                    {
                        "access_token": access_token,
                        "refresh_token": str(token_payload.get("refresh_token") or authed_user.get("refresh_token") or ""),
                        "expires_at": expires_at,
                    },
                    {
                        "subject": team_id + ":" + user_id,
                        "label": str(profile.get("team") or team.get("name") or team_id) + "/" +
                                 str(profile.get("user") or user_id),
                    },
                    _scope_list(authed_user.get("scope") or token_payload.get("scope") or ""),
                )
            if provider_id == "github":
                response = await client.post(
                    spec["token_url"],
                    data={
                        "client_id": config["client_id"], "client_secret": config["client_secret"],
                        "code": code, "redirect_uri": uri, "code_verifier": verifier,
                    },
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                token_payload = response.json()
                access_token = str(token_payload.get("access_token") or "")
                if not access_token or token_payload.get("error"):
                    raise PluginConnectionError("GitHub OAuth token exchange failed")
                profile_response = await client.get(
                    spec["api_base"] + "/user",
                    headers={"Authorization": "Bearer " + access_token, "Accept": "application/vnd.github+json",
                             "X-GitHub-Api-Version": "2022-11-28"},
                )
                profile_response.raise_for_status()
                profile = profile_response.json()
                scopes = _scope_list(profile_response.headers.get("X-OAuth-Scopes", ""))
                expires_in = token_payload.get("expires_in")
                expires_at = int(time.time()) + max(60, int(expires_in)) if expires_in else None
                return (
                    {
                        "access_token": access_token,
                        "refresh_token": str(token_payload.get("refresh_token") or ""),
                        "expires_at": expires_at,
                    },
                    {"subject": str(profile.get("id") or profile.get("login") or ""),
                     "label": str(profile.get("login") or profile.get("name") or "GitHub account")},
                    scopes,
                )
            response = await client.post(
                spec["token_url"],
                data={
                    "client_id": config["client_id"], "client_secret": config["client_secret"],
                    "code": code, "redirect_uri": uri, "code_verifier": verifier,
                    "grant_type": "authorization_code",
                },
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            token_payload = response.json()
            access_token = str(token_payload.get("access_token") or "")
            if not access_token or token_payload.get("error"):
                raise PluginConnectionError("Google OAuth token exchange failed")
            profile_response = await client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": "Bearer " + access_token},
            )
            profile_response.raise_for_status()
            profile = profile_response.json()
            if profile.get("email_verified") is False:
                raise PluginConnectionError("Google account email is not verified")
            expires_in = int(token_payload.get("expires_in") or 3600)
            return (
                {
                    "access_token": access_token,
                    "refresh_token": str(token_payload.get("refresh_token") or ""),
                    "expires_at": int(time.time()) + max(60, expires_in),
                },
                {"subject": str(profile.get("sub") or profile.get("email") or ""),
                 "label": str(profile.get("email") or profile.get("name") or "Google account")},
                _scope_list(token_payload.get("scope") or " ".join([
                    "openid", "email", "profile", "https://www.googleapis.com/auth/gmail.readonly"
                ])),
            )

    @app.get("/api/user/plugins/oauth/{provider_id}/callback")
    async def finish_plugin_oauth(provider_id: str, request: Request) -> RedirectResponse:
        if provider_id not in PROVIDERS:
            return RedirectResponse("/chat?tab=plugins&plugin_error=unknown_provider", status_code=303, headers=_PRIVATE_HEADERS)
        user = getattr(request.app.state, "user_accounts", None)
        authenticated = user.authenticate(request.cookies.get(USER_SESSION_COOKIE)) if user else None
        if not authenticated or authenticated.get("is_guest"):
            return RedirectResponse("/chat?tab=plugins&plugin_error=login_required", status_code=303, headers=_PRIVATE_HEADERS)
        from .web_chat_identity_v1 import web_chat_session_policy_allows
        if not web_chat_session_policy_allows(request.app, authenticated):
            return RedirectResponse("/chat?tab=plugins&plugin_error=provider_disabled", status_code=303, headers=_PRIVATE_HEADERS)
        state = str(request.query_params.get("state") or "")
        verifier = store.consume_state(state, provider_id, str(authenticated["user_id"]))
        if not verifier:
            return RedirectResponse("/chat?tab=plugins&plugin_error=invalid_state", status_code=303, headers=_PRIVATE_HEADERS)
        code = str(request.query_params.get("code") or "")
        if not code or len(code) > 4096 or request.query_params.get("error"):
            return RedirectResponse("/chat?tab=plugins&plugin_error=authorization_denied", status_code=303, headers=_PRIVATE_HEADERS)
        config = store.provider(provider_id)
        if not config or not config.get("enabled"):
            return RedirectResponse("/chat?tab=plugins&plugin_error=provider_disabled", status_code=303, headers=_PRIVATE_HEADERS)
        try:
            uri = callback_uri(request, provider_id)
            token, profile, scopes = await exchange_oauth_code(provider_id, config, code, uri, verifier)
            if not profile.get("subject"):
                raise PluginConnectionError("Provider account identity is missing")
            store.save_connection(
                str(authenticated["user_id"]), provider_id, profile["subject"],
                profile["label"], token["access_token"], token.get("refresh_token"),
                scopes, token.get("expires_at"),
            )
        except (httpx.HTTPError, ValueError, KeyError, AttributeError, PluginConnectionError):
            return RedirectResponse("/chat?tab=plugins&plugin_error=token_exchange_failed", status_code=303, headers=_PRIVATE_HEADERS)
        return RedirectResponse("/chat?tab=plugins&plugin=connected&provider=" + provider_id, status_code=303, headers=_PRIVATE_HEADERS)

    @app.post("/api/user/plugins/{provider_id}/disconnect")
    async def disconnect_plugin(provider_id: str, request: Request) -> JSONResponse:
        user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(403, "请求来源无效", headers=_PRIVATE_HEADERS)
        if provider_id not in PROVIDERS:
            raise HTTPException(404, "Unknown plugin provider", headers=_PRIVATE_HEADERS)
        try:
            payload = await request.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(422, "Invalid disconnect request", headers=_PRIVATE_HEADERS)
        require_provider_revocation = payload.get("require_provider_revocation", False)
        if type(require_provider_revocation) is not bool:
            raise HTTPException(422, "require_provider_revocation must be a boolean", headers=_PRIVATE_HEADERS)

        user_id = str(user["user_id"])
        connection = store.connection(user_id, provider_id)
        config = store.provider(provider_id)
        revocation_status = "not_connected"
        if connection:
            if not config or not config.get("client_id") or not config.get("client_secret"):
                revocation_status = "unavailable"
            else:
                try:
                    async with httpx.AsyncClient(
                        timeout=httpx.Timeout(8.0, connect=3.0), follow_redirects=False,
                    ) as client:
                        if provider_id == "slack":
                            response = await client.post(
                                "https://slack.com/api/auth.revoke",
                                headers={"Authorization": "Bearer " + connection["access_token"]},
                            )
                            response.raise_for_status()
                            payload = response.json()
                            if payload.get("ok") is True:
                                revocation_status = "revoked"
                            elif payload.get("error") in {"token_revoked", "not_authed"}:
                                revocation_status = "already_revoked"
                            else:
                                revocation_status = "failed"
                        elif provider_id == "gmail":
                            response = await client.post(
                                "https://oauth2.googleapis.com/revoke",
                                data={"token": connection["access_token"]},
                            )
                        else:
                            response = await client.delete(
                                "https://api.github.com/applications/" + config["client_id"] + "/grant",
                                auth=(config["client_id"], config["client_secret"]),
                                json={"access_token": connection["access_token"]},
                                headers={"Accept": "application/vnd.github+json"},
                            )
                        try:
                            response.raise_for_status()
                            revocation_status = "revoked"
                        except httpx.HTTPStatusError as exc:
                            already_revoked = (
                                provider_id == "github" and exc.response.status_code == 404
                            )
                            if provider_id == "gmail" and exc.response.status_code == 400:
                                try:
                                    already_revoked = response.json().get("error") == "invalid_token"
                                except (ValueError, AttributeError):
                                    already_revoked = False
                            revocation_status = "already_revoked" if already_revoked else "failed"
                except httpx.HTTPError:
                    revocation_status = "failed"

            # A permission downgrade is only safe after the provider confirms
            # revocation (or reports that the token/grant is already gone).
            # Keep the old connection intact when remote revocation is uncertain.
            if require_provider_revocation and revocation_status not in {"revoked", "already_revoked"}:
                raise HTTPException(
                    503,
                    "无法确认撤销旧插件授权。为避免保留过宽权限，已保留当前连接；请稍后重试或先在第三方账户授权设置中撤销此应用。",
                    headers=_PRIVATE_HEADERS,
                )

        store.disconnect(user_id, provider_id)
        return JSONResponse({
            "ok": True,
            "provider_revocation": revocation_status,
        }, headers=_PRIVATE_HEADERS)

    async def access_token_for(
        user_id: str, provider_id: str, *, force_refresh: bool = False,
        rejected_access_token: str | None = None,
    ) -> str:
        lock = token_refresh_locks.get((user_id, provider_id))
        if lock is None:
            lock = token_refresh_locks.setdefault((user_id, provider_id), asyncio.Lock())
        # Keep the lock through provider I/O and durable persistence. The DB
        # claim below also survives a process crash between rotation and save.
        async with lock:
            connection = store.connection(user_id, provider_id)
            if not connection:
                raise HTTPException(409, "请先连接此插件账户", headers=_PRIVATE_HEADERS)
            current_access_token = str(connection["access_token"])
            expires_at = connection.get("expires_at")
            refresh_token = str(connection.get("refresh_token") or "")
            refresh_status = str(connection.get("refresh_status") or "ready")
            provider_name = str(PROVIDERS.get(provider_id, {}).get("name") or "插件")
            unknown_detail = (
                f"{provider_name} OAuth 刷新令牌的消费结果暂不确定，"
                "已持久化暂停复用旧令牌；本轮不会自动重试，请重新连接账户后再继续任务。"
            )
            unknown_headers = {
                **_PRIVATE_HEADERS,
                "X-Chat2API-OAuth-Refresh-Outcome": "unknown",
            }
            reauthorization_headers = {
                **_PRIVATE_HEADERS,
                "X-Chat2API-OAuth-Reauthorization-Required": "true",
            }

            # Check the durable quarantine before considering the cached
            # access-token expiry. A 401-triggered refresh can be ambiguous
            # even while expires_at still lies in the future.
            if refresh_status == "invalid":
                raise HTTPException(
                    409, f"{provider_name} 授权已失效，请重新连接账户",
                    headers=reauthorization_headers,
                )
            if refresh_status != "ready":
                if refresh_status == "refreshing":
                    try:
                        store.mark_refresh_unknown(user_id, provider_id, refresh_token)
                    except Exception:
                        import logging
                        logging.getLogger(__name__).exception(
                            "Plugin OAuth stale refresh claim could not be finalized: provider=%s",
                            provider_id,
                        )
                raise HTTPException(409, unknown_detail, headers=unknown_headers)
            if rejected_access_token and current_access_token != rejected_access_token and (
                not expires_at or int(expires_at) > int(time.time()) + 60
            ):
                return current_access_token
            if not force_refresh and (not expires_at or int(expires_at) > int(time.time()) + 60):
                return current_access_token
            if not refresh_token:
                if provider_id == "github":
                    store.mark_refresh_invalid(user_id, provider_id, refresh_token)
                    raise HTTPException(
                        409, f"{provider_name} 授权已过期，请重新连接账户",
                        headers=reauthorization_headers,
                    )
                store.disconnect(user_id, provider_id)
                raise HTTPException(409, "插件授权已过期，请重新连接账户", headers=_PRIVATE_HEADERS)

            config = store.provider(provider_id)
            if not config or not config.get("enabled"):
                raise HTTPException(403, "插件已由管理员停用", headers=_PRIVATE_HEADERS)

            try:
                claim = store.begin_refresh(user_id, provider_id, refresh_token)
            except Exception as exc:
                # No provider request has been sent yet, so a failed local
                # preflight is safe to retry. If the DB committed the claim
                # before its post-commit hardening failed, release it best-effort.
                try:
                    store.reset_refresh_attempt(user_id, provider_id, refresh_token)
                except Exception:
                    pass
                raise HTTPException(
                    503, "无法安全记录 OAuth 刷新状态，尚未向 GitHub 发送刷新请求，请稍后重试。",
                    headers={**_PRIVATE_HEADERS, "Retry-After": "2"},
                ) from exc

            def latest_valid_access_token() -> str | None:
                latest = store.connection(user_id, provider_id)
                if not latest or str(latest.get("refresh_status") or "ready") != "ready":
                    return None
                changed = (
                    str(latest.get("access_token") or "") != current_access_token
                    or str(latest.get("refresh_token") or "") != refresh_token
                    or str(latest.get("created_at") or "") != str(connection.get("created_at") or "")
                )
                latest_expiry = latest.get("expires_at")
                if changed and (
                    not latest_expiry or int(latest_expiry) > int(time.time()) + 60
                ):
                    return str(latest.get("access_token") or "") or None
                return None

            if claim != "claimed":
                latest_token = latest_valid_access_token()
                if latest_token:
                    return latest_token
                if claim == "refreshing":
                    try:
                        store.mark_refresh_unknown(user_id, provider_id, refresh_token)
                    except Exception:
                        pass
                if claim in {"refreshing", "unknown"}:
                    raise HTTPException(409, unknown_detail, headers=unknown_headers)
                if claim == "changed":
                    raise HTTPException(409, "插件账户授权已更新，请重新发起本轮任务", headers=_PRIVATE_HEADERS)
                raise HTTPException(409, "插件账户授权状态已改变，请重新连接账户", headers=_PRIVATE_HEADERS)

            import logging
            logger = logging.getLogger(__name__)

            def quarantine_refresh() -> None:
                try:
                    store.mark_refresh_unknown(user_id, provider_id, refresh_token)
                except Exception:
                    # The durable "refreshing" claim remains fail-closed if
                    # even this status update cannot be committed.
                    logger.exception(
                        "Plugin OAuth refresh quarantine persistence failed: provider=%s",
                        provider_id,
                    )

            def resolve_refresh_error(error_code: str) -> str | None:
                if error_code in {"bad_refresh_token", "invalid_grant", "invalid_token"}:
                    latest_token = latest_valid_access_token()
                    if latest_token:
                        return latest_token
                    # GitHub's rotating refresh-token rejection is definitive.
                    # Preserve its account row and mark it invalid so Mode 2
                    # can stop cleanly without changing the connection binding.
                    if provider_id == "github":
                        store.mark_refresh_invalid(user_id, provider_id, refresh_token)
                        raise HTTPException(
                            409, f"{provider_name} 授权已失效，请重新连接账户",
                            headers=reauthorization_headers,
                        )
                    store.disconnect(user_id, provider_id)
                    raise HTTPException(
                        409, f"{provider_name} 授权已失效，请重新连接账户",
                        headers=_PRIVATE_HEADERS,
                    )
                if error_code in {
                    "invalid_client", "incorrect_client_credentials",
                    "unauthorized_client", "unsupported_grant_type",
                }:
                    store.reset_refresh_attempt(user_id, provider_id, refresh_token)
                    raise HTTPException(
                        502, f"{provider_name} OAuth 客户端配置或授权类型无效，请管理员检查配置。",
                        headers=_PRIVATE_HEADERS,
                    )
                return None

            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(15.0, connect=5.0), follow_redirects=False,
                ) as client:
                    response = await client.post(
                        PROVIDERS[provider_id]["token_url"],
                        data={
                            "client_id": config["client_id"], "client_secret": config["client_secret"],
                            "refresh_token": refresh_token, "grant_type": "refresh_token",
                        },
                        headers={"Accept": "application/json"},
                    )
                    try:
                        response.raise_for_status()
                    except httpx.HTTPStatusError as exc:
                        try:
                            error_payload = response.json()
                            refresh_error = (
                                str(error_payload.get("error") or "")
                                if isinstance(error_payload, dict) else ""
                            )
                        except (ValueError, AttributeError):
                            refresh_error = ""
                        latest_token = resolve_refresh_error(refresh_error)
                        if latest_token:
                            return latest_token
                        raise
                    try:
                        payload = response.json()
                    except (ValueError, AttributeError) as exc:
                        quarantine_refresh()
                        raise HTTPException(502, unknown_detail, headers=unknown_headers) from exc
            except HTTPException:
                raise
            except (httpx.ConnectTimeout, httpx.ConnectError, httpx.PoolTimeout) as exc:
                # These failures occur before an HTTP request can be sent.
                # Releasing the claim is safe; the caller may retry later.
                try:
                    store.reset_refresh_attempt(user_id, provider_id, refresh_token)
                except Exception:
                    logger.exception(
                        "Plugin OAuth pre-connect failure could not release refresh claim: provider=%s",
                        provider_id,
                    )
                raise HTTPException(
                    503, f"{provider_name} OAuth 服务连接未建立，刷新请求尚未发送，可以安全重试。",
                    headers={**_PRIVATE_HEADERS, "Retry-After": "2"},
                ) from exc
            except httpx.HTTPError as exc:
                latest_token = latest_valid_access_token()
                if latest_token:
                    return latest_token
                quarantine_refresh()
                logger.warning(
                    "Plugin OAuth refresh outcome unknown: provider=%s error_type=%s upstream_status=%s",
                    provider_id, type(exc).__name__,
                    exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None,
                )
                raise HTTPException(502, unknown_detail, headers=unknown_headers) from exc

            if not isinstance(payload, dict):
                quarantine_refresh()
                raise HTTPException(502, unknown_detail, headers=unknown_headers)
            refresh_error = str(payload.get("error") or "")
            latest_token = resolve_refresh_error(refresh_error)
            if latest_token:
                return latest_token
            token = str(payload.get("access_token") or "")
            if not token:
                quarantine_refresh()
                raise HTTPException(502, unknown_detail, headers=unknown_headers)
            try:
                expires_seconds = int(payload.get("expires_in") or 3600)
            except (TypeError, ValueError, OverflowError):
                expires_seconds = 3600
            new_expiry = int(time.time()) + max(120, min(expires_seconds, 31_536_000))
            try:
                updated = store.update_access_token(
                    user_id, provider_id, token, payload.get("refresh_token"), new_expiry,
                    expected_refresh_token=refresh_token,
                )
            except Exception as exc:
                latest = store.connection(user_id, provider_id)
                if latest and (
                    str(latest.get("access_token") or "") == token
                    and str(latest.get("refresh_status") or "ready") == "ready"
                ):
                    return token
                quarantine_refresh()
                logger.exception(
                    "Plugin OAuth rotated credentials could not be persisted: provider=%s",
                    provider_id,
                )
                raise HTTPException(502, unknown_detail, headers=unknown_headers) from exc
            if updated:
                return token
            latest_token = latest_valid_access_token()
            if latest_token:
                return latest_token
            quarantine_refresh()
            raise HTTPException(409, unknown_detail, headers=unknown_headers)

    @app.post("/api/user/plugins/{provider_id}/tools/{tool_name}")
    async def run_plugin_tool(
        provider_id: str, tool_name: str, request: Request,
    ) -> JSONResponse:
        user = current_user(request)
        if not same_origin_admin_request(request):
            raise HTTPException(403, "请求来源无效", headers=_PRIVATE_HEADERS)
        if provider_id not in PROVIDERS:
            raise HTTPException(404, "Unknown plugin provider", headers=_PRIVATE_HEADERS)
        config = store.provider(provider_id)
        if not config or not config.get("enabled"):
            raise HTTPException(403, "插件当前不可用", headers=_PRIVATE_HEADERS)
        if provider_id == "github" and tool_name in _GITHUB_WRITE_TOOL_NAMES:
            raise HTTPException(
                403,
                "GitHub 写入必须由 Web Chat 服务端 Mode 2 工具计划执行，禁止客户端直接调用写入接口。",
                headers=_PRIVATE_HEADERS,
            )
        try:
            payload = await request.json()
        except ValueError:
            payload = {}
        if not isinstance(payload, dict):
            raise HTTPException(422, "Invalid plugin tool input", headers=_PRIVATE_HEADERS)
        user_id = str(user["user_id"])
        lease_headers = [request.headers.get(name) for name in (
            "X-Chat2API-Plugin-Conversation", "X-Chat2API-Plugin-Message",
            "X-Chat2API-Plugin-Holder", "X-Chat2API-Plugin-Round")]
        if not any(value is not None for value in lease_headers):
            return await execute_provider_tool(user, provider_id, tool_name, payload)
        cid, mid, holder, round_text = lease_headers
        if (not all(isinstance(value, str) and 1 <= len(value) <= 128 for value in (cid, mid, holder))
                or not isinstance(round_text, str)
                or not re.fullmatch(r"(?:[1-9]|[12][0-9]|3[0-6])", round_text)):
            raise HTTPException(422, "Invalid plugin execution lease", headers=_PRIVATE_HEADERS)
        conversations = getattr(request.app.state, "web_chat_conversations", None)
        if conversations is None:
            raise HTTPException(503, "Plugin result journal unavailable", headers=_PRIVATE_HEADERS)
        # Cached results are still gated by a currently authorized connection.
        connection = store.connection(user_id, provider_id)
        if not connection or (
                provider_id == "slack" and _slack_missing_scopes(
                    tool_name, connection.get("scopes"), str(payload.get("channel") or ""))):
            raise HTTPException(409, "请重新连接插件账户并授予所需只读权限", headers=_PRIVATE_HEADERS)
        key = (user_id, cid, mid, holder, int(round_text), provider_id + "." + tool_name, payload)
        non_idempotent = provider_id == "github" and tool_name in _GITHUB_WRITE_TOOL_NAMES
        try:
            claimed = await asyncio.to_thread(
                conversations.plugin_result, *key, non_idempotent=non_idempotent,
            )
        except ValueError as exc:
            raise HTTPException(422, "Invalid durable tool arguments", headers=_PRIVATE_HEADERS) from exc
        binding = plugin_connection_binding(store,user_id,provider_id)

        def durable_result_headers(value: Any) -> dict[str, str]:
            retry_headers = _safe_retry_after_header(
                value.get("headers") if isinstance(value, dict) else None,
            )
            headers = {**_PRIVATE_HEADERS, **retry_headers}
            if isinstance(value, dict) and value.get("oauth_refresh_outcome") == "unknown":
                headers["X-Chat2API-OAuth-Refresh-Outcome"] = "unknown"
            if isinstance(value, dict) and value.get("write_outcome") == "unknown":
                headers["X-Chat2API-GitHub-Write-Outcome"] = "unknown"
            return headers

        if claimed["state"] == "uncertain":
            saved = dict(claimed.get("result") or {})
            saved["connection_binding"] = binding
            return JSONResponse(
                saved.get("body") if isinstance(saved.get("body"), dict) else {
                    "detail": "GitHub 写入结果不确定；为防止重复提交，本次没有再次执行。",
                },
                status_code=int(saved.get("status") or 409),
                headers=durable_result_headers(saved),
            )
        if claimed["state"] == "running":
            # A previous browser attempt may still be finishing after its local
            # timeout. Wait for its durable result instead of returning a false
            # conflict or issuing a duplicate provider request.
            for _ in range(40):
                await _plugin_sleep(0.25)
                claimed = await asyncio.to_thread(conversations.plugin_result, *key)
                if claimed["state"] != "running":
                    break
            if not binding or plugin_connection_binding(store,user_id,provider_id) != binding:
                raise HTTPException(409, "插件账户已改变；请重新发起查询", headers=_PRIVATE_HEADERS)
            if claimed["state"] == "running":
                raise HTTPException(
                    503, "插件查询仍在执行，稍后重试将复用同一结果",
                    headers={**_PRIVATE_HEADERS, "Retry-After": "2"},
                )
        if claimed["state"] == "completed":
            saved = claimed["result"]
            if saved.get("connection_binding") != binding or not binding:
                raise HTTPException(409, "插件账户已改变；请重新发起查询", headers=_PRIVATE_HEADERS)
            return JSONResponse(
                saved["body"], status_code=saved["status"],
                headers=durable_result_headers(saved),
            )
        if claimed["state"] != "claimed":
            raise HTTPException(409, "Plugin execution lease is stale or call is already running", headers=_PRIVATE_HEADERS)
        try:
            response = await execute_provider_tool(user, provider_id, tool_name, payload)
            result = {"status": response.status_code, "body": json.loads(response.body)}
            retry_headers = _safe_retry_after_header(response.headers)
            if retry_headers:
                result["headers"] = retry_headers
        except HTTPException as exc:
            refresh_unknown = (
                isinstance(exc.headers, dict)
                and exc.headers.get("X-Chat2API-OAuth-Refresh-Outcome") == "unknown"
            )
            write_unknown = (
                isinstance(exc.headers, dict)
                and exc.headers.get("X-Chat2API-GitHub-Write-Outcome") == "unknown"
            )
            # Read-only transient errors can release their lease for a safe
            # retry. Writes are never replayed after an HTTP error, and an
            # ambiguous rotating OAuth refresh is cached even for reads.
            if (exc.status_code in {408, 425, 429, 500, 502, 503, 504}
                    and not non_idempotent and not refresh_unknown):
                if not binding or plugin_connection_binding(store,user_id,provider_id) != binding:
                    raise HTTPException(409, "插件账户已改变；请重新发起查询", headers=_PRIVATE_HEADERS) from exc
                released = await asyncio.to_thread(conversations.release_plugin_result, *key)
                if not released.get("released"):
                    raise HTTPException(409, "Plugin retry lease was superseded", headers=_PRIVATE_HEADERS) from exc
                raise HTTPException(
                    exc.status_code, str(exc.detail)[:1000],
                    headers={**_PRIVATE_HEADERS, **_safe_retry_after_header(exc.headers)},
                ) from exc
            result = {"status": exc.status_code, "body": {"detail": str(exc.detail)[:1000]}}
            if refresh_unknown:
                result["oauth_refresh_outcome"] = "unknown"
            if write_unknown:
                result["write_outcome"] = "unknown"
            retry_headers = _safe_retry_after_header(exc.headers)
            if retry_headers:
                result["headers"] = retry_headers
        try:
            if not binding or plugin_connection_binding(store,user_id,provider_id) != binding:
                raise HTTPException(409, "插件账户已改变；请重新发起查询", headers=_PRIVATE_HEADERS)
            result["connection_binding"] = binding
            committed = await asyncio.to_thread(conversations.plugin_result, *key, result)
        except ValueError as exc:
            raise HTTPException(503, "Plugin result exceeds durable limit", headers=_PRIVATE_HEADERS) from exc
        if committed["state"] != "completed":
            raise HTTPException(409, "Plugin execution lease was superseded", headers=_PRIVATE_HEADERS)
        return JSONResponse(
            committed["result"]["body"], status_code=committed["result"]["status"],
            headers=durable_result_headers(committed["result"]),
        )

    async def execute_provider_tool(user: dict[str, Any], provider_id: str, tool_name: str,
                                    payload: dict[str, Any]) -> JSONResponse:
        user_id = str(user["user_id"])
        config = store.provider(provider_id)
        if not config or not config.get("enabled"):
            raise HTTPException(403, "插件当前不可用", headers=_PRIVATE_HEADERS)
        connection = store.connection(user_id, provider_id)
        if provider_id == "slack" and connection:
            channel = str(payload.get("channel") or "")
            missing = _slack_missing_scopes(tool_name, connection.get("scopes"), channel)
            if missing:
                raise HTTPException(409, "Slack 授权缺少所需只读权限，请重新连接账户", headers=_PRIVATE_HEADERS)
        pagination: dict[str, Any] | None = None
        summary: dict[str, Any] | None = None
        try:
            token = await access_token_for(user_id, provider_id)
        except httpx.HTTPError as exc:
            # Log only the failure class/status, never OAuth URLs, token
            # request bodies, client secrets or provider error payloads.
            import logging
            logging.getLogger(__name__).warning(
                "Plugin OAuth refresh failed: provider=%s error_type=%s upstream_status=%s",
                provider_id, type(exc).__name__,
                exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None,
            )
            raise HTTPException(502, "插件授权刷新暂时失败，请稍后重试", headers=_PRIVATE_HEADERS) from exc
        timeout = httpx.Timeout(
            60.0 if provider_id == "github" and tool_name in {"create_file", "update_file"} and payload.get("file_id") else 15.0,
            connect=5.0,
        )
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                if provider_id == "github":
                    github_headers = {
                        "Authorization": "Bearer " + token,
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    }

                    repository_visibility_cache: dict[str, dict[str, Any]] = {}

                    async def github_request(method: str, url: str, **kwargs: Any) -> Any:
                        nonlocal token
                        parsed_url = urlsplit(url)
                        path_parts = [part for part in parsed_url.path.split("/") if part]
                        if (not config.get("private_repos")
                                and "repo" in set(_scope_list(connection.get("scopes") if connection else []))
                                and parsed_url.scheme == "https"
                                and parsed_url.netloc.lower() == "api.github.com"
                                and len(path_parts) > 3 and path_parts[0] == "repos"):
                            # A legacy broad repo grant must not bypass the administrator's
                            # current public-only policy through any repository subresource.
                            await github_repository_allowed(path_parts[1] + "/" + path_parts[2])
                        response = await _github_request_with_retry(client, method, url, **kwargs)
                        if response.status_code == 401:
                            # A provider-side 401 may be an expired access token even
                            # when its cached expires_at is still in the future.
                            token = await access_token_for(
                                user_id, provider_id, force_refresh=True, rejected_access_token=token,
                            )
                            request_headers = kwargs.get("headers")
                            if isinstance(request_headers, dict):
                                request_headers["Authorization"] = "Bearer " + token
                            response = await _github_request_with_retry(client, method, url, **kwargs)
                        return response

                    async def github_repository_allowed(repository: str) -> dict[str, Any] | None:
                        scopes = set(_scope_list(connection.get("scopes") if connection else []))
                        if config.get("private_repos") or "repo" not in scopes:
                            return None
                        normalized = _github_repo_name(repository)
                        cache_key = normalized.lower()
                        cached = repository_visibility_cache.get(cache_key)
                        if cached is not None:
                            return cached
                        response = await github_request(
                            "GET", "https://api.github.com/repos/" + normalized,
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        metadata = response.json()
                        if not isinstance(metadata, dict) or type(metadata.get("private")) is not bool:
                            raise HTTPException(502, "GitHub 仓库可见性信息格式无效，已拒绝访问", headers=_PRIVATE_HEADERS)
                        if metadata.get("private") is True:
                            raise HTTPException(
                                403,
                                "管理员已关闭私有仓库访问；当前连接仅允许通过 Chat2API 访问公开仓库",
                                headers=_PRIVATE_HEADERS,
                            )
                        repository_visibility_cache[cache_key] = metadata
                        return metadata

                    def cache_public_repository_rows(rows: Any) -> None:
                        scopes = set(_scope_list(connection.get("scopes") if connection else []))
                        if config.get("private_repos") or "repo" not in scopes or not isinstance(rows, list):
                            return
                        for row in rows:
                            if not isinstance(row, dict):
                                continue
                            full_name = str(row.get("full_name") or "").strip()
                            if not _GITHUB_REPO.fullmatch(full_name) or row.get("private") is True:
                                continue
                            cached = dict(row)
                            # These rows came from a visibility=public listing endpoint.
                            cached["private"] = False
                            repository_visibility_cache[full_name.lower()] = cached

                    async def github_write_request(method: str, url: str, **kwargs: Any) -> Any:
                        """Send one non-idempotent GitHub write; never auto-retry ambiguous outcomes."""
                        nonlocal token
                        method = method.upper()
                        if method not in {"POST", "PUT", "PATCH", "DELETE"}:
                            raise ValueError("unsupported GitHub write method")
                        request_method = getattr(client, method.lower(), None)
                        if not callable(request_method):
                            raise ValueError("GitHub write method is unavailable")
                        try:
                            response = await request_method(url, **kwargs)
                        except (httpx.TimeoutException, httpx.TransportError) as exc:
                            raise HTTPException(
                                409, "GitHub 写入请求发生网络中断，提交结果暂不确定；请先重新读取文件、分支或 PR 状态，确认未写入后再重试",
                                headers=_PRIVATE_HEADERS,
                            ) from exc
                        if response.status_code == 401:
                            token = await access_token_for(
                                user_id, provider_id, force_refresh=True, rejected_access_token=token,
                            )
                            request_headers = kwargs.get("headers")
                            if isinstance(request_headers, dict):
                                request_headers["Authorization"] = "Bearer " + token
                            try:
                                response = await request_method(url, **kwargs)
                            except (httpx.TimeoutException, httpx.TransportError) as exc:
                                raise HTTPException(
                                    409, "GitHub 刷新授权后的写入结果暂不确定；请先读取仓库确认状态后再重试",
                                    headers=_PRIVATE_HEADERS,
                                ) from exc
                        return response

                    async def github_write_context(repository: str, *, require_push: bool = True) -> dict[str, Any]:
                        if not connection:
                            raise HTTPException(409, "GitHub 账户尚未连接，请先完成 OAuth 授权", headers=_PRIVATE_HEADERS)
                        scopes = set(_scope_list(connection.get("scopes") or []))
                        profile_response = await github_request(
                            "GET", "https://api.github.com/user", headers=github_headers,
                        )
                        profile_response.raise_for_status()
                        profile = profile_response.json()
                        subject = str(profile.get("id") or "") if isinstance(profile, dict) else ""
                        login = str(profile.get("login") or "") if isinstance(profile, dict) else ""
                        expected_subject = str(connection.get("provider_subject") or "")
                        if not subject or subject != expected_subject or not login:
                            raise HTTPException(409, "GitHub 授权账户身份校验失败，请重新连接账户", headers=_PRIVATE_HEADERS)
                        repository_response = await github_request(
                            "GET", "https://api.github.com/repos/" + repository,
                            headers=github_headers,
                        )
                        repository_response.raise_for_status()
                        metadata = repository_response.json()
                        if not isinstance(metadata, dict) or type(metadata.get("private")) is not bool:
                            raise HTTPException(502, "GitHub 仓库权限信息格式无效，已拒绝写入", headers=_PRIVATE_HEADERS)
                        if not config.get("private_repos") and "repo" in scopes and metadata.get("private") is False:
                            repository_visibility_cache[repository.lower()] = metadata
                        if metadata.get("private") is True:
                            if not config.get("private_repos") or "repo" not in scopes:
                                raise HTTPException(403, "当前 OAuth 授权不包含该私有仓库的访问范围，已拒绝写入", headers=_PRIVATE_HEADERS)
                        elif not ({"public_repo","repo"} & scopes):
                            raise HTTPException(
                                403,
                                "当前 GitHub 授权只有读取权限。公开仓库写入需要 public_repo 或 repo Scope，已拒绝写入",
                                headers=_PRIVATE_HEADERS,
                            )
                        if metadata.get("archived") is True:
                            raise HTTPException(409, "目标仓库已归档，GitHub 插件不会向归档仓库写入", headers=_PRIVATE_HEADERS)
                        if require_push:
                            permissions = metadata.get("permissions")
                            if not isinstance(permissions, dict) or permissions.get("push") is not True:
                                raise HTTPException(403, "当前 GitHub 账户对该仓库没有 push 权限，已拒绝写入", headers=_PRIVATE_HEADERS)
                        return metadata

                    repository_read_metadata = None
                    if tool_name not in _GITHUB_WRITE_TOOLS and tool_name != "search_issues":
                        repository_value = payload.get("repository")
                        if repository_value is not None:
                            repository_read_metadata = await github_repository_allowed(
                                _github_repo_name(repository_value),
                            )

                    if tool_name == "list_user_repositories":
                        if set(payload) - {"page"}:
                            raise HTTPException(422, "list_user_repositories only accepts an optional page", headers=_PRIVATE_HEADERS)
                        requested_page = _github_page(payload.get("page"))
                        data = []
                        profile_response = await github_request(
                            "GET", "https://api.github.com/user", headers=github_headers,
                        )
                        profile_response.raise_for_status()
                        profile = profile_response.json()
                        login = str(profile.get("login") or "").strip() if isinstance(profile, dict) else ""
                        subject = str(profile.get("id") or login) if isinstance(profile, dict) else ""
                        expected_subject = str(connection.get("provider_subject") or "") if connection else ""
                        if (not expected_subject
                                or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login)
                                or subject != expected_subject):
                            raise HTTPException(409, "GitHub 授权账户身份校验失败，请重新连接账户", headers=_PRIVATE_HEADERS)
                        granted_scopes = set(_scope_list(connection.get("scopes") if connection else []))
                        private_access = bool(config.get("private_repos")) and "repo" in granted_scopes
                        public_repo_access = not private_access and bool({"public_repo","repo"} & granted_scopes)
                        repository_affiliation = (
                            "owner,collaborator,organization_member"
                            if private_access or public_repo_access else "owner"
                        )
                        if private_access or public_repo_access:
                            repository_url = "https://api.github.com/user/repos"
                            repository_params = {
                                "affiliation": repository_affiliation,
                                "visibility": "all" if private_access else "public",
                                "per_page": 50, "sort": "updated", "direction": "desc",
                            }
                        else:
                            repository_url = "https://api.github.com/users/" + login + "/repos"
                            repository_params = {
                                "type": "owner", "per_page": 50,
                                "sort": "updated", "direction": "desc",
                            }
                        if requested_page > 1:
                            response = await github_request(
                                "GET", repository_url,
                                params={**repository_params, "page": requested_page}, headers=github_headers,
                            )
                            response.raise_for_status()
                            page_rows = response.json()
                            if not isinstance(page_rows, list):
                                raise HTTPException(502, "GitHub 返回的仓库列表格式无效", headers=_PRIVATE_HEADERS)
                            cache_public_repository_rows(page_rows)
                            for row in page_rows[:50]:
                                if not isinstance(row, dict):
                                    continue
                                full_name = str(row.get("full_name") or "").strip()
                                if not _GITHUB_REPO.fullmatch(full_name):
                                    continue
                                is_private = row.get("private") is True
                                if is_private and not private_access:
                                    continue
                                data.append({
                                    "full_name": full_name,
                                    "description": str(row.get("description") or "")[:320],
                                    "url": row.get("html_url"),
                                    "private": is_private,
                                    "default_branch": str(row.get("default_branch") or "")[:200],
                                    "language": str(row.get("language") or "")[:100],
                                    "stars": row.get("stargazers_count"),
                                    "forks": row.get("forks_count"),
                                    "open_issues": row.get("open_issues_count"),
                                    "updated_at": row.get("updated_at"),
                                })
                            pagination = {
                                "page": requested_page, "per_page": 50,
                                "has_more": _github_has_more(response),
                            }
                            summary = {
                                "account_login": login,
                                "account_url": "https://github.com/" + login,
                                "affiliation": repository_affiliation,
                                "visibility_scope": "public_and_private" if private_access else "public_only",
                                "private_access_available": private_access,
                                "page_only": True,
                                "note": "当前为分段读取的第 " + str(requested_page) + " 页；完整数量统计以第 1 页汇总为准。",
                            }
                            if public_repo_access:
                                summary["public_access_available"] = True
                        else:
                            public_count = 0
                            private_count = 0
                            visible_count = 0
                            pages_read = 0
                            upstream_has_more = False
                            for upstream_page in range(1, 101):
                                params = {**repository_params, "page": upstream_page}
                                response = await github_request(
                                    "GET", repository_url, params=params, headers=github_headers,
                                )
                                response.raise_for_status()
                                page_rows = response.json()
                                if not isinstance(page_rows, list):
                                    raise HTTPException(502, "GitHub 返回的仓库列表格式无效", headers=_PRIVATE_HEADERS)
                                cache_public_repository_rows(page_rows)
                                pages_read = upstream_page
                                for row in page_rows[:50]:
                                    if not isinstance(row, dict):
                                        continue
                                    full_name = str(row.get("full_name") or "").strip()
                                    if not _GITHUB_REPO.fullmatch(full_name):
                                        continue
                                    is_private = row.get("private") is True
                                    if is_private and not private_access:
                                        continue
                                    if is_private:
                                        private_count += 1
                                    else:
                                        public_count += 1
                                    visible_count += 1
                                    if len(data) < 50:
                                        data.append({
                                            "full_name": full_name,
                                            "description": str(row.get("description") or "")[:320],
                                            "url": row.get("html_url"),
                                            "private": is_private,
                                            "default_branch": str(row.get("default_branch") or "")[:200],
                                            "language": str(row.get("language") or "")[:100],
                                            "stars": row.get("stargazers_count"),
                                            "forks": row.get("forks_count"),
                                            "open_issues": row.get("open_issues_count"),
                                            "updated_at": row.get("updated_at"),
                                        })
                                upstream_has_more = _github_has_more(response)
                                if not upstream_has_more:
                                    break
                            pagination_complete = not upstream_has_more
                            notes = []
                            if not private_access and public_repo_access:
                                notes.append("当前 OAuth 授予 public_repo：已按授权范围枚举账户拥有、协作及组织成员可访问的公开仓库；Private 仓库不会被请求或返回。")
                            elif not private_access:
                                notes.append("当前 OAuth 未授予 public_repo/repo：只能列出账户拥有的 Public 仓库；Private 数量和账户总数无法确认，协作/组织成员仓库范围无法完整枚举。")
                            else:
                                notes.append("已完整读取当前 OAuth 账户拥有、协作或作为组织成员可访问的 Public 与 Private 仓库。")
                            if upstream_has_more:
                                notes.append("仓库列表达到 100 页安全上限，当前计数仅覆盖已读取部分。")
                            summary = {
                                "account_login": login,
                                "account_url": "https://github.com/" + login,
                                "affiliation": repository_affiliation,
                                "visibility_scope": "public_and_private" if private_access else "public_only",
                                "private_access_available": private_access,
                                "visible_count": visible_count,
                                "total_count": visible_count if private_access and pagination_complete else None,
                                "public_count": public_count,
                                "private_count": private_count if private_access else None,
                                "public_count_complete": pagination_complete,
                                "private_count_complete": private_access and pagination_complete,
                                "count_complete": private_access and pagination_complete,
                                "pagination_complete": pagination_complete,
                                "pages_read": pages_read,
                                "sampled_repository_count": len(data),
                                "sample_truncated": False,
                                "max_pages_reached": upstream_has_more,
                                "note": " ".join(notes),
                            }
                            if public_repo_access:
                                summary["public_access_available"] = True
                            pagination = {
                                "page": 1, "per_page": 50,
                                "has_more": visible_count > 50 or upstream_has_more,
                                "pages_read": pages_read,
                                "total_count": visible_count,
                            }

                    elif tool_name == "analyze_user_repositories":
                        if set(payload) - {"page"}:
                            raise HTTPException(422, "analyze_user_repositories only accepts an optional page", headers=_PRIVATE_HEADERS)
                        page = _github_page(payload.get("page"))
                        profile_response = await github_request(
                            "GET", "https://api.github.com/user", headers=github_headers,
                        )
                        profile_response.raise_for_status()
                        profile = profile_response.json()
                        login = str(profile.get("login") or "").strip() if isinstance(profile, dict) else ""
                        subject = str(profile.get("id") or login) if isinstance(profile, dict) else ""
                        expected_subject = str(connection.get("provider_subject") or "") if connection else ""
                        if (not expected_subject
                                or not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", login)
                                or subject != expected_subject):
                            raise HTTPException(409, "GitHub 授权账户身份校验失败，请重新连接账户", headers=_PRIVATE_HEADERS)
                        granted_scopes = set(_scope_list(connection.get("scopes") if connection else []))
                        private_access = bool(config.get("private_repos")) and "repo" in granted_scopes
                        public_repo_access = not private_access and bool({"public_repo","repo"} & granted_scopes)
                        repository_affiliation = (
                            "owner,collaborator,organization_member"
                            if private_access or public_repo_access else "owner"
                        )
                        if private_access or public_repo_access:
                            repository_url = "https://api.github.com/user/repos"
                            repository_params = {
                                "affiliation": repository_affiliation,
                                "visibility": "all" if private_access else "public", "per_page": 10,
                                "sort": "updated", "direction": "desc", "page": page,
                            }
                        else:
                            repository_url = "https://api.github.com/users/" + login + "/repos"
                            repository_params = {
                                "type": "owner", "per_page": 10,
                                "sort": "updated", "direction": "desc", "page": page,
                            }
                        response = await github_request(
                            "GET", repository_url, params=repository_params, headers=github_headers,
                        )
                        response.raise_for_status()
                        repo_rows = response.json()
                        if not isinstance(repo_rows, list):
                            raise HTTPException(502, "GitHub 返回的仓库列表格式无效", headers=_PRIVATE_HEADERS)
                        cache_public_repository_rows(repo_rows)
                        semaphore = asyncio.Semaphore(6)

                        async def bounded_get(url: str, params: dict[str, Any] | None = None) -> Any:
                            async with semaphore:
                                return await github_request("GET", url, params=params, headers=github_headers)

                        async def read_root_file(full_name: str, branch: str, filename: str) -> str:
                            safe_path = filename.strip()
                            if not safe_path or "/" in safe_path or "\\" in safe_path:
                                return ""
                            encoded_path = quote(safe_path, safe="")
                            url = "https://api.github.com/repos/" + full_name + "/contents/" + encoded_path
                            file_response = await bounded_get(url, {"ref": branch} if branch else None)
                            if file_response.status_code == 404:
                                return ""
                            file_response.raise_for_status()
                            file_row = file_response.json()
                            encoded = file_row.get("content") if isinstance(file_row, dict) else None
                            if not isinstance(encoded, str) or len(encoded) > 1_500_000:
                                return ""
                            try:
                                return base64.b64decode("".join(encoded.split())).decode("utf-8", errors="replace")[:16000]
                            except (ValueError, TypeError):
                                return ""

                        async def analyze_one(repo_row: dict[str, Any]) -> dict[str, Any] | None:
                            full_name = str(repo_row.get("full_name") or "").strip()
                            if not _GITHUB_REPO.fullmatch(full_name):
                                return None
                            is_private = repo_row.get("private") is True
                            if is_private and not private_access:
                                return None
                            branch = str(repo_row.get("default_branch") or "").strip()[:200]
                            root_url = "https://api.github.com/repos/" + full_name + "/contents"
                            async with semaphore:
                                root_response = await github_request(
                                    "GET", root_url, params={"ref": branch} if branch else None,
                                    headers=github_headers,
                                )
                            if root_response.status_code == 404:
                                return {
                                    "full_name": full_name,
                                    "description": str(repo_row.get("description") or "")[:200],
                                    "url": repo_row.get("html_url"), "private": is_private,
                                    "default_branch": branch, "language": str(repo_row.get("language") or "")[:100],
                                    "project_type": "无法读取（仓库可能已移动或授权不足）",
                                    "technology_stack": [], "frameworks": [], "dependencies": [],
                                    "internal_dependencies": [], "shared_dependencies": [],
                                    "analysis_confidence": "none", "analysis_notes": "无法读取仓库根目录。",
                                }
                            root_response.raise_for_status()
                            root_rows = root_response.json()
                            if not isinstance(root_rows, list):
                                root_rows = []
                            root_names = [
                                str(item.get("name") or "")[:160] for item in root_rows
                                if isinstance(item, dict) and item.get("type") == "file"
                            ]
                            lower_to_name = {name.lower(): name for name in root_names}
                            readme_path = next((
                                lower_to_name[key] for key in ("readme.md", "readme.rst", "readme.txt", "readme")
                                if key in lower_to_name
                            ), "")
                            language = str(repo_row.get("language") or "")[:100]
                            candidates = {
                                "python": ("pyproject.toml", "requirements.txt"),
                                "javascript": ("package.json",), "typescript": ("package.json",),
                                "go": ("go.mod",), "rust": ("cargo.toml",),
                                "java": ("pom.xml", "build.gradle", "build.gradle.kts"),
                                "php": ("composer.json",), "ruby": ("gemfile",),
                                "dart": ("pubspec.yaml",),
                            }
                            manifest_keys = candidates.get(language.lower(), (
                                "package.json", "pyproject.toml", "requirements.txt", "go.mod",
                                "cargo.toml", "pom.xml", "composer.json", "gemfile", "pubspec.yaml",
                            ))
                            manifest_path = next((
                                lower_to_name[key] for key in manifest_keys if key in lower_to_name
                            ), "")
                            if not manifest_path:
                                manifest_path = next((
                                    name for name in root_names if name.lower().endswith(".csproj")
                                ), "")
                            readme_text, manifest_text, language_response = await asyncio.gather(
                                read_root_file(full_name, branch, readme_path) if readme_path else _plugin_sleep(0, result=""),
                                read_root_file(full_name, branch, manifest_path) if manifest_path else _plugin_sleep(0, result=""),
                                bounded_get("https://api.github.com/repos/" + full_name + "/languages"),
                            )
                            if language_response.status_code == 404:
                                languages = {}
                            else:
                                language_response.raise_for_status()
                                raw_languages = language_response.json()
                                languages = raw_languages if isinstance(raw_languages, dict) else {}
                            language_names = [
                                str(key) for key, _ in sorted(languages.items(), key=lambda item: item[1], reverse=True)[:6]
                            ]
                            if not language_names and language:
                                language_names = [language]
                            package_name, dependencies = _github_manifest_dependencies(manifest_path, manifest_text)
                            project_type, frameworks, technology_stack = _github_project_profile(
                                str(repo_row.get("description") or "")[:240], readme_text, language,
                                dependencies, root_names,
                            )
                            readme_plain = re.sub(r"\x60{3}[\s\S]*?\x60{3}", " ", readme_text)
                            readme_plain = re.sub(r"(?m)^#+\s*", "", readme_plain)
                            readme_plain = re.sub(r"<[^>]+>", " ", readme_plain)
                            readme_summary = re.sub(r"\s+", " ", readme_plain).strip()[:240]
                            repo_mentions = list(dict.fromkeys(re.findall(
                                r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100})(?![A-Za-z0-9_.-])",
                                readme_text,
                            )))[:6]
                            return {
                                "full_name": full_name,
                                "description": str(repo_row.get("description") or "")[:200],
                                "url": repo_row.get("html_url"), "private": is_private,
                                "default_branch": branch, "language": language,
                                "languages": language_names, "package_name": package_name,
                                "project_type": project_type, "technology_stack": technology_stack,
                                "frameworks": frameworks, "manifest": manifest_path,
                                "dependencies": dependencies, "internal_dependencies": [],
                                "shared_dependencies": [], "repository_mentions": repo_mentions,
                                "readme_summary": readme_summary,
                                "analysis_confidence": "high" if readme_text and manifest_text else
                                    "medium" if readme_text or manifest_text else "low",
                                "analysis_notes": "" if manifest_text else "未发现受支持的根目录依赖清单；依赖关系分析可能不完整。",
                            }

                        analyzed = await asyncio.gather(*[
                            analyze_one(row) for row in repo_rows[:10] if isinstance(row, dict)
                        ])
                        data = [row for row in analyzed if isinstance(row, dict)]
                        repo_index: dict[str, str] = {}
                        for row in data:
                            full_name = row.get("full_name")
                            slug = str(full_name).split("/", 1)[-1].lower() if isinstance(full_name, str) else ""
                            package_name = str(row.get("package_name") or "").lower()
                            if slug:
                                repo_index[slug] = full_name
                            if package_name:
                                repo_index[package_name] = full_name
                        dependency_counts: dict[str, int] = {}
                        for row in data:
                            for dependency in row.get("dependencies", []):
                                dependency_counts[dependency.lower()] = dependency_counts.get(dependency.lower(), 0) + 1
                        page_repo_names = {item.get("full_name") for item in data}
                        for row in data:
                            internal = []
                            for dependency in row.get("dependencies", []):
                                normalized = dependency.lower().split("/")[-1].lstrip("@")
                                target = repo_index.get(normalized)
                                if target and target != row.get("full_name"):
                                    internal.append(target)
                            row["internal_dependencies"] = list(dict.fromkeys(internal))[:6]
                            row["shared_dependencies"] = [
                                dependency for dependency in row.get("dependencies", [])
                                if dependency_counts.get(dependency.lower(), 0) > 1
                            ][:6]
                            row["related_repositories"] = [
                                name for name in row.get("repository_mentions", []) if name in page_repo_names
                            ][:6]
                        summary = {
                            "account_login": login, "account_url": "https://github.com/" + login,
                            "affiliation": repository_affiliation,
                            "visibility_scope": "public_and_private" if private_access else "public_only",
                            "private_access_available": private_access, "page": page, "per_page": 10,
                            "repositories_analyzed": len(data),
                            "analysis_scope": "根目录 README、根目录依赖清单和 GitHub Languages；不递归扫描 monorepo 子目录。",
                            "note": "依赖关系仅按清单中的直接依赖、仓库包名及 README 明确仓库引用建立；共同依赖不等同于项目之间存在调用关系。",
                        }
                        if public_repo_access:
                            summary["public_access_available"] = True
                        pagination = {"page": page, "per_page": 10, "has_more": _github_has_more(response)}
                    elif tool_name == "search_repositories":
                        query = payload.get("query")
                        query = query.strip() if isinstance(query, str) else ""
                        if not query or len(query) > 200:
                            raise HTTPException(422, "query must contain 1-200 characters", headers=_PRIVATE_HEADERS)
                        if not config.get("private_repos"):
                            if re.search(r"(?:^|\s)is:(?:private|internal)\b", query, re.IGNORECASE):
                                raise HTTPException(403, "管理员已关闭私有仓库访问；仓库搜索仅允许公开仓库", headers=_PRIVATE_HEADERS)
                            if not re.search(r"(?:^|\s)is:public\b", query, re.IGNORECASE):
                                query += " is:public"
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/search/repositories",
                            params={"q": query, "per_page": 10, "page": page, "sort": "updated", "order": "desc"},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        data = [{
                            "full_name": row.get("full_name"), "description": row.get("description"),
                            "url": row.get("html_url"), "stars": row.get("stargazers_count"),
                            "language": row.get("language"), "private": row.get("private"),
                            "default_branch": row.get("default_branch"),
                        } for row in raw.get("items", [])[:10] if isinstance(row, dict)
                            and (config.get("private_repos") or row.get("private") is not True)]
                        pagination = {
                            "page": page, "per_page": 10, "has_more": _github_has_more(response),
                            "total_count": raw.get("total_count") if type(raw.get("total_count")) is int else None,
                            "incomplete_results": bool(raw.get("incomplete_results")),
                        }
                    elif tool_name == "get_repository":
                        repository = _github_repo_name(payload.get("repository"))
                        if repository_read_metadata is not None:
                            row = repository_read_metadata
                        else:
                            response = await github_request("GET", 
                                "https://api.github.com/repos/" + repository,
                                headers=github_headers,
                            )
                            response.raise_for_status()
                            row = response.json()
                        if not isinstance(row, dict) or type(row.get("private")) is not bool:
                            raise HTTPException(502, "GitHub 仓库可见性信息格式无效", headers=_PRIVATE_HEADERS)
                        if row.get("private") is True and not config.get("private_repos"):
                            raise HTTPException(403, "当前 GitHub 管理策略不允许访问该私有仓库", headers=_PRIVATE_HEADERS)
                        data = [{
                            "full_name": row.get("full_name"),
                            "description": row.get("description"),
                            "url": row.get("html_url"),
                            "private": row.get("private"),
                            "default_branch": row.get("default_branch"),
                            "language": row.get("language"),
                            "stars": row.get("stargazers_count"),
                            "forks": row.get("forks_count"),
                            "open_issues": row.get("open_issues_count"),
                            "updated_at": row.get("updated_at"),
                        }]
                    elif tool_name == "list_issues":
                        repository = _github_repo_name(payload.get("repository"))
                        state = payload.get("state", "open")
                        if not isinstance(state, str) or state not in {"open", "closed", "all"}:
                            raise HTTPException(422, "state must be open, closed or all", headers=_PRIVATE_HEADERS)
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/issues",
                            params={"state": state, "per_page": 20, "page": page},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        data = [{
                            "number": row.get("number"), "title": row.get("title"),
                            "state": row.get("state"), "url": row.get("html_url"),
                            "body": str(row.get("body") or "")[:2000],
                            "labels": [str(label.get("name") or "") for label in row.get("labels", [])[:10] if isinstance(label, dict)],
                            "updated_at": row.get("updated_at"),
                        } for row in response.json()[:20] if isinstance(row, dict) and not row.get("pull_request")]
                        pagination = {"page": page, "per_page": 20, "has_more": _github_has_more(response)}
                    elif tool_name == "get_issue":
                        repository = _github_repo_name(payload.get("repository"))
                        issue_number = _github_resource_number(payload.get("issue_number"))
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/issues/" + str(issue_number),
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        row = response.json()
                        if not isinstance(row, dict) or row.get("pull_request"):
                            raise HTTPException(404, "GitHub Issue not found", headers=_PRIVATE_HEADERS)
                        data = [{
                            "number": row.get("number"), "title": row.get("title"),
                            "state": row.get("state"), "url": row.get("html_url"),
                            "body": str(row.get("body") or "")[:12000],
                            "labels": [str(label.get("name") or "") for label in row.get("labels", [])[:20] if isinstance(label, dict)],
                            "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
                            "closed_at": row.get("closed_at"),
                        }]
                    elif tool_name == "list_pull_requests":
                        repository = _github_repo_name(payload.get("repository"))
                        state = payload.get("state", "open")
                        if not isinstance(state, str) or state not in {"open", "closed", "all"}:
                            raise HTTPException(422, "state must be open, closed or all", headers=_PRIVATE_HEADERS)
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/pulls",
                            params={"state": state, "per_page": 20, "page": page, "sort": "updated", "direction": "desc"},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        data = [{
                            "number": row.get("number"), "title": row.get("title"),
                            "state": row.get("state"), "url": row.get("html_url"),
                            "body": str(row.get("body") or "")[:2000],
                            "draft": bool(row.get("draft")),
                            "head": str((row.get("head") or {}).get("ref") or "")[:200],
                            "base": str((row.get("base") or {}).get("ref") or "")[:200],
                            "updated_at": row.get("updated_at"),
                        } for row in response.json()[:20] if isinstance(row, dict)]
                        pagination = {"page": page, "per_page": 20, "has_more": _github_has_more(response)}
                    elif tool_name == "get_pull_request":
                        repository = _github_repo_name(payload.get("repository"))
                        issue_number = _github_resource_number(payload.get("pull_number"))
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/pulls/" + str(issue_number),
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        row = response.json()
                        linked_issue_refs = []
                        linked_issues = _github_linked_issue_numbers(row.get("body"))
                        linked_issues_complete = False
                        linked_issues_has_more = False
                        linked_issues_next_cursor = None
                        owner, repo_name = repository.split("/", 1)
                        linked_query = """
                            query($owner: String!, $name: String!, $number: Int!, $after: String) {
                              repository(owner: $owner, name: $name) {
                                pullRequest(number: $number) {
                                  closingIssuesReferences(first: 30, after: $after) {
                                    nodes { number title state url repository { nameWithOwner } }
                                    pageInfo { hasNextPage endCursor }
                                  }
                                }
                              }
                            }
                        """
                        try:
                            linked_response = await github_request(
                                "POST", "https://api.github.com/graphql",
                                json={"query": linked_query, "variables": {
                                    "owner": owner, "name": repo_name, "number": issue_number, "after": None,
                                }},
                                headers=github_headers,
                            )
                            if linked_response.status_code in {401, 429} or (
                                linked_response.status_code == 403 and (
                                    linked_response.headers.get("X-RateLimit-Remaining") == "0"
                                    or linked_response.headers.get("Retry-After")
                                )
                            ):
                                linked_response.raise_for_status()
                            if linked_response.status_code == 200:
                                linked_raw = linked_response.json()
                                linked_pull = (((linked_raw.get("data") or {}).get("repository") or {}).get("pullRequest") or {})
                                linked_connection = linked_pull.get("closingIssuesReferences") or {}
                                linked_nodes = linked_connection.get("nodes") or []
                                linked_page_info = linked_connection.get("pageInfo") or {}
                                if isinstance(linked_raw, dict) and not linked_raw.get("errors") and isinstance(linked_nodes, list):
                                    linked_issue_refs = [{
                                        "repository": str(((item.get("repository") or {}).get("nameWithOwner")) or "")[:220],
                                        "number": item.get("number"),
                                        "title": str(item.get("title") or "")[:300],
                                        "state": str(item.get("state") or "")[:40],
                                        "url": str(item.get("url") or "")[:2048],
                                    } for item in linked_nodes[:30] if isinstance(item, dict)
                                        and _GITHUB_REPO.fullmatch(str(((item.get("repository") or {}).get("nameWithOwner")) or ""))
                                        and type(item.get("number")) is int and 1 <= item["number"] <= 2_147_483_647]
                                    if not config.get("private_repos") and "repo" in set(_scope_list(connection.get("scopes") if connection else [])):
                                        linked_issue_refs = [
                                            item for item in linked_issue_refs
                                            if item["repository"].lower() == repository.lower()
                                        ]
                                    linked_issues = list(dict.fromkeys([
                                        *linked_issues,
                                        *(item["number"] for item in linked_issue_refs if item["repository"].lower() == repository.lower()),
                                    ]))[:30]
                                    linked_issues_has_more = linked_page_info.get("hasNextPage") is True
                                    cursor_value = linked_page_info.get("endCursor")
                                    if linked_issues_has_more and isinstance(cursor_value, str) and cursor_value:
                                        linked_issues_next_cursor = _github_cursor(cursor_value)
                                    linked_issues_complete = (
                                        isinstance(linked_page_info, dict)
                                        and type(linked_page_info.get("hasNextPage")) is bool
                                        and not linked_issues_has_more
                                    )
                        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
                            linked_issues_complete = False
                        data = [{
                            "number": row.get("number"), "title": row.get("title"),
                            "state": row.get("state"), "url": row.get("html_url"),
                            "body": str(row.get("body") or "")[:12000],
                            "draft": bool(row.get("draft")),
                            "merged": bool(row.get("merged")),
                            "mergeable": row.get("mergeable"),
                            "head": str((row.get("head") or {}).get("ref") or "")[:200],
                            "base": str((row.get("base") or {}).get("ref") or "")[:200],
                            "head_sha": str((row.get("head") or {}).get("sha") or "")[:40],
                            "base_sha": str((row.get("base") or {}).get("sha") or "")[:40],
                            "linked_issues": linked_issues,
                            "linked_issue_refs": linked_issue_refs,
                            "linked_issues_complete": linked_issues_complete,
                            "linked_issues_has_more": linked_issues_has_more,
                            "linked_issues_next_cursor": linked_issues_next_cursor,
                            "changed_files": row.get("changed_files"),
                            "additions": row.get("additions"), "deletions": row.get("deletions"),
                            "commits": row.get("commits"), "created_at": row.get("created_at"),
                            "updated_at": row.get("updated_at"),
                        }]
                    elif tool_name == "list_pull_request_linked_issues":
                        repository = _github_repo_name(payload.get("repository"))
                        pull_number = _github_resource_number(payload.get("pull_number"))
                        cursor = _github_cursor(payload.get("cursor"))
                        if cursor is None:
                            raise HTTPException(422, "cursor is required to continue linked Issues", headers=_PRIVATE_HEADERS)
                        owner, repo_name = repository.split("/", 1)
                        linked_query = """
                            query($owner: String!, $name: String!, $number: Int!, $after: String) {
                              repository(owner: $owner, name: $name) {
                                pullRequest(number: $number) {
                                  closingIssuesReferences(first: 30, after: $after) {
                                    nodes { number title state url repository { nameWithOwner } }
                                    pageInfo { hasNextPage endCursor }
                                  }
                                }
                              }
                            }
                        """
                        response = await github_request(
                            "POST", "https://api.github.com/graphql",
                            json={"query": linked_query, "variables": {
                                "owner": owner, "name": repo_name, "number": pull_number, "after": cursor,
                            }},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict) or raw.get("errors"):
                            raise HTTPException(502, "GitHub linked Issue pagination failed", headers=_PRIVATE_HEADERS)
                        pull = (((raw.get("data") or {}).get("repository") or {}).get("pullRequest") or {})
                        connection = pull.get("closingIssuesReferences") or {}
                        nodes = connection.get("nodes") or []
                        page_info = connection.get("pageInfo") or {}
                        if not pull or not isinstance(nodes, list) or not isinstance(page_info, dict):
                            raise HTTPException(404, "GitHub Pull Request linked Issues not found", headers=_PRIVATE_HEADERS)
                        linked_issue_refs = [{
                            "repository": str(((item.get("repository") or {}).get("nameWithOwner")) or "")[:220],
                            "number": item.get("number"),
                            "title": str(item.get("title") or "")[:300],
                            "state": str(item.get("state") or "")[:40],
                            "url": str(item.get("url") or "")[:2048],
                        } for item in nodes[:30] if isinstance(item, dict)
                            and _GITHUB_REPO.fullmatch(str(((item.get("repository") or {}).get("nameWithOwner")) or ""))
                            and type(item.get("number")) is int and 1 <= item["number"] <= 2_147_483_647]
                        if not config.get("private_repos") and "repo" in set(_scope_list(connection.get("scopes") if connection else [])):
                            linked_issue_refs = [
                                item for item in linked_issue_refs
                                if item["repository"].lower() == repository.lower()
                            ]
                        has_more = page_info.get("hasNextPage") is True
                        next_cursor = page_info.get("endCursor") if has_more else None
                        if has_more and (not isinstance(next_cursor, str) or not next_cursor):
                            raise HTTPException(502, "GitHub linked Issue page omitted its continuation cursor", headers=_PRIVATE_HEADERS)
                        linked_issues = [
                            item["number"] for item in linked_issue_refs
                            if item["repository"].lower() == repository.lower()
                        ]
                        data = [{
                            "repository": repository, "pull_number": pull_number,
                            "linked_issue_refs": linked_issue_refs, "linked_issues": linked_issues,
                            "linked_issues_has_more": has_more,
                            "linked_issues_next_cursor": next_cursor,
                            "linked_issues_complete": not has_more,
                        }]
                        pagination = {
                            "page": 1, "per_page": 30, "has_more": has_more,
                            "next_cursor": next_cursor,
                        }
                    elif tool_name == "get_pull_request_files":
                        repository = _github_repo_name(payload.get("repository"))
                        pull_number = _github_resource_number(payload.get("pull_number"))
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/pulls/" + str(pull_number) + "/files",
                            params={"per_page": 30, "page": page},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        payload_rows = response.json()
                        if not isinstance(payload_rows, list):
                            raise HTTPException(502, "GitHub returned an invalid pull request file list", headers=_PRIVATE_HEADERS)
                        has_more = _github_has_more(response)
                        pagination = {"page": page, "per_page": 30, "has_more": has_more}
                        data = [{
                            "repository": repository,
                            "number": pull_number,
                            "page": page,
                            "has_more": has_more,
                            "filename": str(row.get("filename") or "")[:500],
                            "status": str(row.get("status") or "")[:40],
                            "additions": row.get("additions"),
                            "deletions": row.get("deletions"),
                            "changes": row.get("changes"),
                            "sha": str(row.get("sha") or "")[:40],
                            "previous_filename": str(row.get("previous_filename") or "")[:500],
                            "url": row.get("blob_url") or row.get("html_url"),
                            "patch_available": isinstance(row.get("patch"), str),
                            "patch": str(row.get("patch") or "")[:2000],
                            "patch_truncated": len(str(row.get("patch") or "")) > 2000,
                        } for row in payload_rows[:30] if isinstance(row, dict)]
                    elif tool_name == "get_pull_request_file_patch":
                        repository = _github_repo_name(payload.get("repository"))
                        pull_number = _github_resource_number(payload.get("pull_number"))
                        path, encoded_path = _github_file_path(payload.get("path"))
                        offset = _github_offset(payload.get("offset"))
                        pr_response = await github_request(
                            "GET", "https://api.github.com/repos/" + repository + "/pulls/" + str(pull_number),
                            headers=github_headers,
                        )
                        pr_response.raise_for_status()
                        pr_row = pr_response.json()
                        base_sha = str(((pr_row.get("base") or {}).get("sha")) or "")
                        head_sha = str(((pr_row.get("head") or {}).get("sha")) or "")
                        if not re.fullmatch(r"[0-9a-fA-F]{40}", base_sha) or not re.fullmatch(r"[0-9a-fA-F]{40}", head_sha):
                            raise HTTPException(502, "GitHub Pull Request 缺少有效的 base/head SHA", headers=_PRIVATE_HEADERS)
                        file_row = None
                        for file_page in range(1, 31):
                            files_response = await github_request(
                                "GET", "https://api.github.com/repos/" + repository + "/pulls/" + str(pull_number) + "/files",
                                params={"per_page": 100, "page": file_page}, headers=github_headers,
                            )
                            files_response.raise_for_status()
                            file_rows = files_response.json()
                            if not isinstance(file_rows, list):
                                raise HTTPException(502, "GitHub returned an invalid pull request file list", headers=_PRIVATE_HEADERS)
                            file_row = next((row for row in file_rows if isinstance(row, dict) and row.get("filename") == path), None)
                            if file_row or not _github_has_more(files_response):
                                break
                        if not file_row:
                            raise HTTPException(404, "文件不属于该 Pull Request，或超出 GitHub 文件列表上限", headers=_PRIVATE_HEADERS)
                        patch_value = file_row.get("patch")
                        patch_source = "github"
                        source_truncated = False
                        if isinstance(patch_value, str):
                            patch_text = patch_value
                            if len(patch_text) > 300_000:
                                patch_text = patch_text[:300_000]
                                source_truncated = True
                        else:
                            patch_source = "reconstructed"
                            old_path = str(file_row.get("previous_filename") or path)
                            async def read_text_at_ref(file_path: str, commit_ref: str) -> str | None:
                                _, safe_path = _github_file_path(file_path)
                                content_response = await github_request(
                                    "GET", "https://api.github.com/repos/" + repository + "/contents/" + safe_path,
                                    params={"ref": commit_ref}, headers=github_headers,
                                )
                                if content_response.status_code == 404:
                                    return ""
                                content_response.raise_for_status()
                                content_row = content_response.json()
                                encoded = content_row.get("content") if isinstance(content_row, dict) else None
                                size = content_row.get("size") if isinstance(content_row, dict) else None
                                if type(size) is not int or size > 1_000_000 or not isinstance(encoded, str):
                                    return None
                                try:
                                    decoded = base64.b64decode("".join(encoded.split()), validate=False)
                                    text_value = decoded.decode("utf-8")
                                except (ValueError, UnicodeDecodeError):
                                    return None
                                return None if "\x00" in text_value else text_value
                            # Avoid racing a one-time rotating refresh token on simultaneous 401s.
                            old_text = await read_text_at_ref(old_path, base_sha)
                            new_text = await read_text_at_ref(path, head_sha)
                            if old_text is None or new_text is None:
                                patch_text = ""
                                patch_source = "unavailable"
                            else:
                                chunks = []
                                patch_chars = 0
                                for line in difflib.unified_diff(
                                    old_text.splitlines(keepends=True), new_text.splitlines(keepends=True),
                                    fromfile="a/" + old_path, tofile="b/" + path,
                                ):
                                    if patch_chars + len(line) > 300_000:
                                        source_truncated = True
                                        break
                                    chunks.append(line)
                                    patch_chars += len(line)
                                patch_text = "".join(chunks)
                        patch_length = len(patch_text)
                        chunk_size = 4500
                        if offset > patch_length:
                            raise HTTPException(416, "patch offset exceeds available diff length", headers=_PRIVATE_HEADERS)
                        patch_chunk = patch_text[offset:offset + chunk_size]
                        next_offset = offset + len(patch_chunk)
                        has_more = next_offset < patch_length
                        patch_available = patch_source != "unavailable"
                        data = [{
                            "repository": repository, "pull_number": pull_number,
                            "filename": path, "previous_filename": str(file_row.get("previous_filename") or "")[:500],
                            "status": str(file_row.get("status") or "")[:40],
                            "additions": file_row.get("additions"), "deletions": file_row.get("deletions"),
                            "changes": file_row.get("changes"), "sha": str(file_row.get("sha") or "")[:40],
                            "patch": patch_chunk, "patch_offset": offset, "patch_length": patch_length,
                            "patch_available": patch_available, "patch_source": patch_source,
                            "patch_truncated": has_more or source_truncated,
                            "source_truncated": source_truncated,
                            "has_more": has_more, "next_offset": next_offset if has_more else None,
                            "url": file_row.get("html_url") or ("https://github.com/" + repository + "/pull/" + str(pull_number)),
                        }]
                        pagination = {"offset": offset, "has_more": has_more, "next_offset": next_offset if has_more else None}
                    elif tool_name == "list_commits":
                        repository = _github_repo_name(payload.get("repository"))
                        page = _github_page(payload.get("page"))
                        params = {"per_page": 20, "page": page}
                        ref = _github_ref(payload.get("ref"))
                        if ref:
                            params["sha"] = ref
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/commits",
                            params=params,
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        data = [{
                            "sha": str(row.get("sha") or "")[:40],
                            "message": str(((row.get("commit") or {}).get("message")) or "")[:1200],
                            "author": str((((row.get("commit") or {}).get("author")) or {}).get("name") or "")[:200],
                            "date": str((((row.get("commit") or {}).get("author")) or {}).get("date") or "")[:80],
                            "url": row.get("html_url"),
                        } for row in response.json()[:20] if isinstance(row, dict)]
                        pagination = {"page": page, "per_page": 20, "has_more": _github_has_more(response)}
                    elif tool_name == "search_code":
                        query = payload.get("query")
                        query = query.strip() if isinstance(query, str) else ""
                        if not query or len(query) > 256:
                            raise HTTPException(422, "query must contain 1-256 characters", headers=_PRIVATE_HEADERS)
                        scopes = set(_scope_list(connection.get("scopes") if connection else []))
                        if not config.get("private_repos") and "repo" in scopes:
                            repo_qualifiers = re.findall(
                                r"(?<![A-Za-z0-9_.-])repo:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)",
                                query, re.IGNORECASE,
                            )
                            if not repo_qualifiers or re.search(r"\b(?:OR|NOT)\b", query, re.IGNORECASE):
                                raise HTTPException(
                                    403,
                                    "管理员已关闭私有仓库访问；代码搜索必须限定单个公开仓库 repo:owner/name",
                                    headers=_PRIVATE_HEADERS,
                                )
                            if len(set(repo_qualifiers)) != 1:
                                raise HTTPException(403, "当前仅允许在一个已验证的公开仓库内进行代码搜索", headers=_PRIVATE_HEADERS)
                            for repository_name in sorted(set(repo_qualifiers), key=str.lower):
                                await github_repository_allowed(_github_repo_name(repository_name))
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/search/code",
                            params={"q": query, "per_page": 10, "page": page},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        data = []
                        for row in raw.get("items", [])[:10]:
                            if not isinstance(row, dict):
                                continue
                            repository = str(((row.get("repository") or {}).get("full_name")) or "")[:240]
                            path_value = str(row.get("path") or "")[:500]
                            html_url = row.get("html_url")
                            ref_value = None
                            if isinstance(html_url, str) and path_value:
                                parsed_url = urlsplit(html_url)
                                marker = "/blob/"
                                suffix = "/" + path_value
                                if (parsed_url.scheme == "https" and parsed_url.netloc.lower() == "github.com"
                                    and marker in parsed_url.path):
                                    ref_path = unquote(parsed_url.path.split(marker, 1)[1])
                                    if ref_path.endswith(suffix):
                                        candidate = ref_path[:-len(suffix)]
                                        if candidate and len(candidate) <= 255 and not any(ord(char) < 32 or ord(char) == 127 for char in candidate):
                                            ref_value = candidate
                            data.append({
                                "repository": repository, "path": path_value,
                                "url": html_url, "sha": str(row.get("sha") or "")[:40],
                                "ref": ref_value,
                            })
                        pagination = {
                            "page": page, "per_page": 10, "has_more": _github_has_more(response),
                            "total_count": raw.get("total_count") if type(raw.get("total_count")) is int else None,
                            "incomplete_results": bool(raw.get("incomplete_results")),
                        }
                    elif tool_name in {"list_issue_comments", "list_pull_reviews", "list_pull_review_comments", "list_pull_comments", "list_branches"}:
                        repository = _github_repo_name(payload.get("repository"))
                        page = _github_page(payload.get("page"))
                        if tool_name == "list_branches":
                            suffix = "/branches"
                        elif tool_name == "list_issue_comments":
                            number = _github_resource_number(payload.get("issue_number"))
                            suffix = f"/issues/{number}/comments"
                        else:
                            number = _github_resource_number(payload.get("pull_number"))
                            if tool_name == "list_pull_comments":
                                suffix = f"/issues/{number}/comments"
                            else:
                                suffix = f"/pulls/{number}/" + ("reviews" if tool_name == "list_pull_reviews" else "comments")
                        per_page = 20 if tool_name == "list_branches" else 5
                        response = await github_request("GET",
                            "https://api.github.com/repos/" + repository + suffix,
                            params={"per_page": per_page, "page": page}, headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, list):
                            raise HTTPException(502, "Invalid GitHub list response", headers=_PRIVATE_HEADERS)
                        if tool_name == "list_branches":
                            data = [{
                                "repository": repository, "name": str(row.get("name") or "")[:255],
                                "sha": str((row.get("commit") or {}).get("sha") or "")[:40],
                                "protected": row.get("protected") is True,
                                "url": "https://github.com/" + repository + "/tree/" + quote(str(row.get("name") or ""), safe=""),
                            } for row in raw[:20] if isinstance(row, dict)]
                        else:
                            data = [{
                                "id": row.get("id"), "number": number,
                                "author": str((row.get("user") or {}).get("login") or "")[:100],
                                "body": str(row.get("body") or "")[:4000],
                                "body_truncated": len(str(row.get("body") or "")) > 4000,
                                "state": row.get("state"), "created_at": row.get("created_at") or row.get("submitted_at"),
                                "updated_at": row.get("updated_at"), "url": row.get("html_url"),
                                "path": str(row.get("path") or "")[:500],
                                "line": row.get("line"), "original_line": row.get("original_line"),
                                "side": row.get("side"), "review_id": row.get("pull_request_review_id"),
                                "in_reply_to_id": row.get("in_reply_to_id"),
                                "commit_id": str(row.get("commit_id") or "")[:40],
                                "diff_hunk": str(row.get("diff_hunk") or "")[:2000],
                                "diff_hunk_truncated": len(str(row.get("diff_hunk") or "")) > 2000,
                            } for row in raw[:per_page] if isinstance(row, dict)]
                        pagination = {"page": page, "per_page": per_page, "has_more": _github_has_more(response)}
                    elif tool_name == "get_commit":
                        repository = _github_repo_name(payload.get("repository"))
                        sha = payload.get("sha")
                        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
                            raise HTTPException(422, "sha must be a 7-40 character hexadecimal commit SHA", headers=_PRIVATE_HEADERS)
                        # GitHub's commit-detail endpoint does not paginate its files array.
                        # It returns at most 300 changed files; never pretend page=N is supported.
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/commits/" + sha,
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict) or not isinstance(raw.get("commit"), dict):
                            raise HTTPException(502, "Invalid GitHub commit response", headers=_PRIVATE_HEADERS)
                        commit = raw["commit"]
                        data = [{
                            "repository": repository, "sha": str(raw.get("sha") or "")[:40],
                            "message": str(commit.get("message") or "")[:3000],
                            "author": str((commit.get("author") or {}).get("name") or "")[:200],
                            "date": (commit.get("author") or {}).get("date"),
                            "url": raw.get("html_url"), "stats": raw.get("stats"),
                            "parents": [str(parent.get("sha") or "")[:40] for parent in (raw.get("parents") or [])[:10] if isinstance(parent, dict)],
                            "files": [{
                                "filename": str(row.get("filename") or "")[:500],
                                "status": str(row.get("status") or "")[:40],
                                "additions": row.get("additions"), "deletions": row.get("deletions"),
                                "url": row.get("blob_url"),
                                "patch": str(row.get("patch") or "")[:1000],
                                "patch_available": isinstance(row.get("patch"), str),
                                "patch_truncated": len(str(row.get("patch") or "")) > 1000,
                            } for row in (raw.get("files") or [])[:20] if isinstance(row, dict)],
                            "files_returned_by_github": len(raw.get("files") or []),
                            "files_included": min(len(raw.get("files") or []), 20),
                            "files_truncated": len(raw.get("files") or []) > 20,
                            "github_api_file_cap_reached": len(raw.get("files") or []) >= 300,
                        }]
                        pagination = {"page": 1, "per_page": 20, "has_more": False}
                    elif tool_name == "compare_commits":
                        repository = _github_repo_name(payload.get("repository"))
                        base_ref = _github_ref(payload.get("base"))
                        head_ref = _github_ref(payload.get("head"))
                        if not base_ref or not head_ref or base_ref == head_ref:
                            raise HTTPException(422, "base and head must be two distinct GitHub refs", headers=_PRIVATE_HEADERS)
                        page = _github_page(payload.get("page"))
                        file_offset = payload.get("file_offset", 0)
                        if type(file_offset) is not int or not 0 <= file_offset <= 280 or file_offset % 20:
                            raise HTTPException(422, "file_offset must be a multiple of 20 between 0 and 280", headers=_PRIVATE_HEADERS)
                        if page != 1 and file_offset:
                            raise HTTPException(422, "file_offset is supported only on compare page 1", headers=_PRIVATE_HEADERS)
                        compare_path = quote(base_ref, safe="/") + "..." + quote(head_ref, safe="/")
                        response = await github_request(
                            "GET", "https://api.github.com/repos/" + repository + "/compare/" + compare_path,
                            params={"per_page": 100, "page": page}, headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict):
                            raise HTTPException(502, "Invalid GitHub compare response", headers=_PRIVATE_HEADERS)
                        raw_files = raw.get("files") if isinstance(raw.get("files"), list) else []
                        files_on_page = raw_files[file_offset:file_offset + 20] if page == 1 else []
                        files_has_more = page == 1 and file_offset + 20 < len(raw_files)
                        next_file_offset = file_offset + 20 if files_has_more else None
                        data = [{
                            "repository": repository, "base": base_ref, "head": head_ref,
                            "status": str(raw.get("status") or "")[:40],
                            "ahead_by": raw.get("ahead_by"), "behind_by": raw.get("behind_by"),
                            "total_commits": raw.get("total_commits"),
                            "merge_base_sha": str(((raw.get("merge_base_commit") or {}).get("sha")) or "")[:40],
                            "commits": [{
                                "sha": str(row.get("sha") or "")[:40],
                                "message": str(((row.get("commit") or {}).get("message")) or "")[:1000],
                                "url": row.get("html_url"),
                            } for row in (raw.get("commits") or [])[:20] if isinstance(row, dict)],
                            "files": [{
                                "filename": str(row.get("filename") or "")[:500],
                                "previous_filename": str(row.get("previous_filename") or "")[:500],
                                "status": str(row.get("status") or "")[:40],
                                "additions": row.get("additions"), "deletions": row.get("deletions"),
                                "changes": row.get("changes"),
                                "patch": str(row.get("patch") or "")[:1000],
                                "patch_available": isinstance(row.get("patch"), str),
                                "patch_truncated": len(str(row.get("patch") or "")) > 1000,
                            } for row in files_on_page[:20] if isinstance(row, dict)],
                            "files_returned_by_github": len(raw_files) if page == 1 else None,
                            "files_included": len(files_on_page) if page == 1 else 0,
                            "files_truncated": files_has_more,
                            "files_has_more": files_has_more,
                            "next_file_offset": next_file_offset,
                            "file_offset": file_offset if page == 1 else None,
                            "files_api_cap_reached": page == 1 and len(raw_files) >= 300,
                            "files_only_on_first_page": True,
                            "files_available_on_this_page": page == 1,
                            "url": "https://github.com/" + repository + "/compare/" + compare_path,
                        }]
                        pagination = {
                            "page": page, "per_page": 100, "has_more": _github_has_more(response),
                            "file_offset": file_offset if page == 1 else None,
                            "files_has_more": files_has_more, "next_file_offset": next_file_offset,
                        }
                    elif tool_name == "list_directory":
                        repository = _github_repo_name(payload.get("repository"))
                        path_value = payload.get("path", "")
                        if path_value == "":
                            directory, encoded_path = "", ""
                        else:
                            directory, encoded_path = _github_file_path(path_value)
                        ref = _github_ref(payload.get("ref"))
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET",
                            "https://api.github.com/repos/" + repository + "/contents" + ("/" + encoded_path if encoded_path else ""),
                            params={"ref": ref} if ref else None, headers=github_headers,
                        )
                        empty_repository = False
                        if response.status_code == 404:
                            try:
                                provider_error = response.json()
                            except (ValueError, AttributeError):
                                provider_error = {}
                            empty_repository = (
                                not directory
                                and isinstance(provider_error, dict)
                                and str(provider_error.get("message") or "").strip().casefold()
                                    == "this repository is empty."
                            )
                            if empty_repository:
                                raw = []
                            else:
                                response.raise_for_status()
                                raw = response.json()
                        else:
                            response.raise_for_status()
                            raw = response.json()
                        if not isinstance(raw, list):
                            raise HTTPException(422, "path must identify a repository directory", headers=_PRIVATE_HEADERS)
                        offset = (page - 1) * 20
                        data = [{
                            "repository": repository, "path": str(row.get("path") or "")[:500],
                            "name": str(row.get("name") or "")[:255],
                            "type": "submodule" if row.get("submodule_git_url") else row.get("type"),
                            "sha": str(row.get("sha") or "")[:40], "size": row.get("size"),
                            "url": row.get("html_url"), "ref": ref,
                        } for row in raw[offset:offset + 20] if isinstance(row, dict)]
                        pagination = {
                            "page": page, "per_page": 20, "has_more": offset + 20 < len(raw),
                            "total_count": len(raw), "incomplete_results": len(raw) >= 1000,
                        }
                        if empty_repository:
                            pagination["empty_repository"] = True
                            summary = {
                                "empty_repository": True,
                                "note": "GitHub reports that this repository has no commits or files.",
                            }
                    elif tool_name == "search_issues":
                        query = payload.get("query")
                        query = query.strip() if isinstance(query, str) else ""
                        if not query or len(query) > 200:
                            raise HTTPException(422, "query must contain 1-200 characters", headers=_PRIVATE_HEADERS)
                        if not config.get("private_repos") and re.search(
                                r"(?:^|\s)is:(?:private|internal)\b", query, re.IGNORECASE):
                            raise HTTPException(403, "管理员已关闭私有仓库访问；Issue 搜索仅允许公开仓库", headers=_PRIVATE_HEADERS)
                        repository_value = payload.get("repository")
                        if repository_value is not None:
                            repository = _github_repo_name(repository_value)
                            if re.search(r"(?:^|\s)repo:", query, re.IGNORECASE):
                                raise HTTPException(422, "Do not combine repository with a repo: search qualifier", headers=_PRIVATE_HEADERS)
                            await github_repository_allowed(repository)
                            query = "repo:" + repository + " " + query
                        if not config.get("private_repos") and not re.search(
                                r"(?:^|\s)is:public\b", query, re.IGNORECASE):
                            query += " is:public"
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/search/issues",
                            params={"q": query, "per_page": 10, "page": page, "sort": "updated", "order": "desc"},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        data = [{
                            "repository": str((row.get("repository_url") or "").rsplit("/repos/", 1)[-1])[:220],
                            "number": row.get("number"), "title": str(row.get("title") or "")[:300],
                            "state": row.get("state"), "is_pull_request": isinstance(row.get("pull_request"), dict),
                            "url": row.get("html_url"), "body": str(row.get("body") or "")[:1800],
                            "body_truncated": len(str(row.get("body") or "")) > 1800,
                            "labels": [str(label.get("name") or "")[:100] for label in (row.get("labels") or [])[:10] if isinstance(label, dict)],
                            "updated_at": row.get("updated_at"),
                        } for row in raw.get("items", [])[:10] if isinstance(row, dict)]
                        pagination = {
                            "page": page, "per_page": 10, "has_more": _github_has_more(response),
                            "total_count": raw.get("total_count") if type(raw.get("total_count")) is int else None,
                            "incomplete_results": raw.get("incomplete_results") is True,
                        }
                    elif tool_name in {"list_releases", "list_tags", "list_workflow_runs"}:
                        repository = _github_repo_name(payload.get("repository"))
                        page = _github_page(payload.get("page"))
                        if tool_name == "list_releases":
                            suffix = "/releases"
                            params = {"per_page": 20, "page": page}
                        elif tool_name == "list_tags":
                            suffix = "/tags"
                            params = {"per_page": 20, "page": page}
                        else:
                            suffix = "/actions/runs"
                            params = {"per_page": 20, "page": page}
                            branch_value = payload.get("branch")
                            if branch_value is not None:
                                if (not isinstance(branch_value, str) or not branch_value.strip()
                                    or len(branch_value) > 255 or any(ord(char) < 32 for char in branch_value)):
                                    raise HTTPException(422, "branch must be a valid branch name", headers=_PRIVATE_HEADERS)
                                params["branch"] = branch_value.strip()
                            status_value = payload.get("status")
                            if status_value is not None:
                                if not isinstance(status_value, str) or status_value not in {"queued", "in_progress", "completed", "waiting", "requested", "pending"}:
                                    raise HTTPException(422, "workflow status is invalid", headers=_PRIVATE_HEADERS)
                                params["status"] = status_value
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + suffix,
                            params=params, headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if tool_name == "list_releases":
                            if not isinstance(raw, list):
                                raise HTTPException(502, "Invalid GitHub releases response", headers=_PRIVATE_HEADERS)
                            data = [{
                                "repository": repository, "id": row.get("id"),
                                "name": str(row.get("name") or row.get("tag_name") or "")[:250],
                                "tag_name": str(row.get("tag_name") or "")[:255],
                                "draft": row.get("draft") is True, "prerelease": row.get("prerelease") is True,
                                "created_at": row.get("created_at"), "published_at": row.get("published_at"),
                                "author": str((row.get("author") or {}).get("login") or "")[:100],
                                "body": str(row.get("body") or "")[:2000],
                                "body_truncated": len(str(row.get("body") or "")) > 2000,
                                "url": row.get("html_url"),
                                "assets": [{
                                    "name": str(asset.get("name") or "")[:200],
                                    "size": asset.get("size"), "download_count": asset.get("download_count"),
                                    "content_type": str(asset.get("content_type") or "")[:100],
                                } for asset in (row.get("assets") or [])[:10] if isinstance(asset, dict)],
                            } for row in raw[:20] if isinstance(row, dict)]
                        elif tool_name == "list_tags":
                            if not isinstance(raw, list):
                                raise HTTPException(502, "Invalid GitHub tags response", headers=_PRIVATE_HEADERS)
                            data = [{
                                "repository": repository, "name": str(row.get("name") or "")[:255],
                                "sha": str((row.get("commit") or {}).get("sha") or "")[:40],
                                "url": "https://github.com/" + repository + "/tree/" + quote(str(row.get("name") or ""), safe=""),
                            } for row in raw[:20] if isinstance(row, dict)]
                        else:
                            runs = raw.get("workflow_runs", []) if isinstance(raw, dict) else []
                            if not isinstance(runs, list):
                                raise HTTPException(502, "Invalid GitHub workflow runs response", headers=_PRIVATE_HEADERS)
                            data = [{
                                "repository": repository, "id": row.get("id"), "name": str(row.get("name") or "")[:200],
                                "display_title": str(row.get("display_title") or row.get("name") or "")[:250],
                                "run_number": row.get("run_number"), "run_attempt": row.get("run_attempt"),
                                "event": str(row.get("event") or "")[:80], "status": row.get("status"),
                                "conclusion": row.get("conclusion"), "branch": str(row.get("head_branch") or "")[:255],
                                "head_sha": str(row.get("head_sha") or "")[:40],
                                "actor": str((row.get("actor") or {}).get("login") or "")[:100],
                                "created_at": row.get("created_at"), "updated_at": row.get("updated_at"),
                                "url": row.get("html_url"),
                            } for row in runs[:20] if isinstance(row, dict)]
                        pagination = {"page": page, "per_page": 20, "has_more": _github_has_more(response)}
                        if tool_name == "list_workflow_runs" and type(raw.get("total_count")) is int:
                            pagination["total_count"] = raw["total_count"]
                    elif tool_name == "list_workflow_run_artifacts":
                        repository = _github_repo_name(payload.get("repository"))
                        run_id = _github_run_id(payload.get("run_id"))
                        page = _github_page(payload.get("page"))
                        response = await github_request(
                            "GET", "https://api.github.com/repos/" + repository + "/actions/runs/" + str(run_id) + "/artifacts",
                            params={"per_page": 20, "page": page}, headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict) or not isinstance(raw.get("artifacts"), list):
                            raise HTTPException(502, "Invalid GitHub workflow artifacts response", headers=_PRIVATE_HEADERS)
                        data = [{
                            "repository": repository, "run_id": run_id,
                            "artifact_id": row.get("id"),
                            "name": str(row.get("name") or "")[:255],
                            "size_in_bytes": row.get("size_in_bytes"),
                            "expired": row.get("expired") is True,
                            "created_at": row.get("created_at"),
                            "expires_at": row.get("expires_at"),
                            "url": "https://github.com/" + repository + "/actions/runs/" + str(run_id),
                        } for row in raw["artifacts"][:20] if isinstance(row, dict)]
                        pagination = {"page": page, "per_page": 20, "has_more": _github_has_more(response),
                                      "total_count": raw.get("total_count") if type(raw.get("total_count")) is int else None}
                    elif tool_name == "get_workflow_run_artifact":
                        repository = _github_repo_name(payload.get("repository"))
                        run_id = _github_run_id(payload.get("run_id"))
                        artifact_id = _github_run_id(payload.get("artifact_id"))
                        file_path = payload.get("file_path")
                        if file_path is not None:
                            file_path, _ = _github_file_path(file_path)
                        offset = _github_offset(payload.get("offset"))
                        if file_path is None and offset:
                            raise HTTPException(422, "offset requires a previously listed file_path", headers=_PRIVATE_HEADERS)
                        metadata_url = (
                            "https://api.github.com/repos/" + repository
                            + "/actions/artifacts/" + str(artifact_id)
                        )
                        metadata_response = await github_request("GET", metadata_url, headers=github_headers)
                        metadata_response.raise_for_status()
                        artifact_metadata = metadata_response.json()
                        if (not isinstance(artifact_metadata,dict)
                                or not isinstance(artifact_metadata.get("workflow_run"),dict)
                                or artifact_metadata["workflow_run"].get("id") != run_id):
                            raise HTTPException(403, "Artifact does not belong to the requested workflow run", headers=_PRIVATE_HEADERS)
                        if artifact_metadata.get("expired") is True:
                            raise HTTPException(410, "GitHub Actions Artifact 已过期", headers=_PRIVATE_HEADERS)
                        artifact_size = artifact_metadata.get("size_in_bytes")
                        if type(artifact_size) is int and artifact_size > _GITHUB_MAX_ASSET_BYTES:
                            raise HTTPException(413, "GitHub Actions Artifact 超出 20 MiB 下载上限", headers=_PRIVATE_HEADERS)
                        api_url = metadata_url + "/zip"
                        response = await github_request("GET", api_url, headers=github_headers)
                        if response.status_code != 302:
                            response.raise_for_status()
                            raise HTTPException(502, "GitHub 未返回可用的 Artifact 下载链接", headers=_PRIVATE_HEADERS)
                        download_url = _github_download_url(response.headers.get("Location"), api_url)
                        downloaded = bytearray()
                        async with client.stream("GET", download_url, headers={"Accept":"application/zip"}) as artifact_response:
                            artifact_response.raise_for_status()
                            content_length = artifact_response.headers.get("Content-Length")
                            if content_length and content_length.isdigit() and int(content_length) > _GITHUB_MAX_ASSET_BYTES:
                                raise HTTPException(413, "GitHub Actions Artifact ZIP 超出 20 MiB 下载上限", headers=_PRIVATE_HEADERS)
                            async for chunk in artifact_response.aiter_bytes():
                                if len(downloaded) + len(chunk) > _GITHUB_MAX_ASSET_BYTES:
                                    raise HTTPException(413, "GitHub Actions Artifact ZIP 超出 20 MiB 下载上限", headers=_PRIVATE_HEADERS)
                                downloaded.extend(chunk)
                        artifact_result = _github_artifact_archive_result(
                            bytes(downloaded), repository=repository, run_id=run_id,
                            artifact_id=artifact_id, file_path=file_path, offset=offset,
                        )
                        data = [artifact_result]
                    elif tool_name == "list_workflow_jobs":
                        repository = _github_repo_name(payload.get("repository"))
                        run_id = _github_run_id(payload.get("run_id"))
                        page = _github_page(payload.get("page"))
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/actions/runs/" + str(run_id) + "/jobs",
                            params={"per_page": 20, "page": page}, headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict) or not isinstance(raw.get("jobs"), list):
                            raise HTTPException(502, "Invalid GitHub workflow jobs response", headers=_PRIVATE_HEADERS)
                        data = [{
                            "repository": repository, "run_id": run_id, "id": row.get("id"),
                            "name": str(row.get("name") or "")[:200], "status": row.get("status"),
                            "conclusion": row.get("conclusion"), "started_at": row.get("started_at"),
                            "completed_at": row.get("completed_at"), "runner_name": str(row.get("runner_name") or "")[:120],
                            "url": row.get("html_url"),
                            "steps": [{
                                "name": str(step.get("name") or "")[:180], "number": step.get("number"),
                                "status": step.get("status"), "conclusion": step.get("conclusion"),
                                "started_at": step.get("started_at"), "completed_at": step.get("completed_at"),
                            } for step in (row.get("steps") or [])[:30] if isinstance(step, dict)],
                        } for row in raw["jobs"][:20] if isinstance(row, dict)]
                        pagination = {"page": page, "per_page": 20, "has_more": _github_has_more(response)}
                    elif tool_name in {"get_workflow_job_logs", "get_workflow_step_logs"}:
                        repository = _github_repo_name(payload.get("repository"))
                        run_id = _github_run_id(payload.get("run_id"))
                        job_id = _github_run_id(payload.get("job_id"))
                        step_number = None
                        if tool_name == "get_workflow_step_logs":
                            step_number = payload.get("step_number")
                            if type(step_number) is not int or not 1 <= step_number <= 1000:
                                raise HTTPException(422, "step_number must be an integer between 1 and 1000", headers=_PRIVATE_HEADERS)
                            suffix = f"/actions/jobs/{job_id}/steps/{step_number}/logs"
                        else:
                            suffix = f"/actions/jobs/{job_id}/logs"
                        api_url = "https://api.github.com/repos/" + repository + suffix
                        response = await github_request("GET", api_url, headers=github_headers)
                        if response.status_code != 302:
                            response.raise_for_status()
                            raise HTTPException(502, "GitHub 未返回可用的 Actions 日志下载链接", headers=_PRIVATE_HEADERS)
                        download_url = _github_download_url(response.headers.get("Location"), api_url)
                        downloaded = bytearray()
                        download_truncated = False
                        async with client.stream(
                            "GET", download_url, headers={"Accept": "text/plain"},
                        ) as log_response:
                            log_response.raise_for_status()
                            async for chunk in log_response.aiter_bytes():
                                remaining = 512 * 1024 - len(downloaded)
                                if remaining <= 0:
                                    download_truncated = True
                                    break
                                if len(chunk) > remaining:
                                    downloaded.extend(chunk[:remaining])
                                    download_truncated = True
                                    break
                                downloaded.extend(chunk)
                        log_text = bytes(downloaded).decode("utf-8", errors="replace")
                        excerpt, error_markers, line_count, excerpt_truncated = _github_log_excerpt(log_text)
                        data = [{
                            "repository": repository, "run_id": run_id, "job_id": job_id,
                            "step_number": step_number,
                            "log_excerpt": excerpt,
                            "error_markers": error_markers,
                            "line_count": line_count,
                            "downloaded_bytes": len(downloaded),
                            "download_truncated": download_truncated,
                            "excerpt_truncated": excerpt_truncated,
                            "url": f"https://github.com/{repository}/actions/runs/{run_id}/job/{job_id}",
                        }]
                    elif tool_name == "list_pull_review_threads":
                        repository = _github_repo_name(payload.get("repository"))
                        pull_number = _github_resource_number(payload.get("pull_number"))
                        cursor = _github_cursor(payload.get("cursor"))
                        owner, repo_name = repository.split("/", 1)
                        graphql_query = """
                            query($owner: String!, $name: String!, $number: Int!, $after: String) {
                              repository(owner: $owner, name: $name) {
                                pullRequest(number: $number) {
                                  reviewThreads(first: 10, after: $after) {
                                    nodes {
                                      id isResolved isOutdated path line originalLine
                                      comments(first: 1) {
                                        nodes {
                                          databaseId author { login } body createdAt url diffHunk
                                          replyTo { databaseId }
                                        }
                                        pageInfo { hasNextPage endCursor }
                                      }
                                    }
                                    pageInfo { hasNextPage endCursor }
                                  }
                                }
                              }
                            }
                        """
                        response = await github_request("POST", 
                            "https://api.github.com/graphql",
                            json={"query": graphql_query, "variables": {
                                "owner": owner, "name": repo_name, "number": pull_number, "after": cursor,
                            }},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict) or raw.get("errors"):
                            raise HTTPException(502, "GitHub review thread query failed", headers=_PRIVATE_HEADERS)
                        pull = (((raw.get("data") or {}).get("repository") or {}).get("pullRequest") or {})
                        if not pull:
                            raise HTTPException(404, "GitHub Pull Request not found", headers=_PRIVATE_HEADERS)
                        threads = pull.get("reviewThreads") or {}
                        if not isinstance(threads, dict):
                            raise HTTPException(502, "Invalid GitHub review thread response", headers=_PRIVATE_HEADERS)
                        thread_nodes = threads.get("nodes")
                        page_info = threads.get("pageInfo")
                        if (not isinstance(thread_nodes, list) or not isinstance(page_info, dict)
                                or type(page_info.get("hasNextPage")) is not bool):
                            raise HTTPException(502, "Invalid GitHub review thread pagination", headers=_PRIVATE_HEADERS)
                        has_more = page_info.get("hasNextPage") is True
                        next_cursor = page_info.get("endCursor") if has_more else None
                        if has_more and (not isinstance(next_cursor, str) or not next_cursor
                                or len(next_cursor) > 1024
                                or any(ord(char) < 32 or ord(char) == 127 for char in next_cursor)):
                            raise HTTPException(502, "GitHub review thread page omitted its continuation cursor", headers=_PRIVATE_HEADERS)
                        for row in thread_nodes[:10]:
                            if not isinstance(row, dict):
                                raise HTTPException(502, "Invalid GitHub review thread item", headers=_PRIVATE_HEADERS)
                            thread_id = row.get("id")
                            if (not isinstance(thread_id, str) or not thread_id.strip() or len(thread_id) > 200
                                    or any(ord(char) < 32 or ord(char) == 127 for char in thread_id)):
                                raise HTTPException(502, "GitHub review thread omitted its thread ID", headers=_PRIVATE_HEADERS)
                            comment_page = row.get("comments") or {}
                            if not isinstance(comment_page, dict):
                                raise HTTPException(502, "Invalid GitHub review thread comment page", headers=_PRIVATE_HEADERS)
                            comment_nodes = comment_page.get("nodes")
                            comment_page_info = comment_page.get("pageInfo")
                            if (not isinstance(comment_nodes, list) or not isinstance(comment_page_info, dict)
                                    or type(comment_page_info.get("hasNextPage")) is not bool):
                                raise HTTPException(502, "Invalid GitHub review thread comment pagination", headers=_PRIVATE_HEADERS)
                            if comment_page_info.get("hasNextPage") is True:
                                comment_cursor = comment_page_info.get("endCursor")
                                if (not isinstance(comment_cursor, str) or not comment_cursor
                                        or len(comment_cursor) > 1024
                                        or any(ord(char) < 32 or ord(char) == 127 for char in comment_cursor)):
                                    raise HTTPException(502, "GitHub review thread omitted its comment continuation cursor", headers=_PRIVATE_HEADERS)
                        data = [{
                            "repository": repository, "pull_number": pull_number,
                            "thread_id": str(row.get("id") or "")[:200],
                            "resolved": row.get("isResolved") is True, "outdated": row.get("isOutdated") is True,
                            "path": str(row.get("path") or "")[:500], "line": row.get("line"),
                            "original_line": row.get("originalLine"),
                            "comments": [{
                                "id": comment.get("databaseId"),
                                "author": str((comment.get("author") or {}).get("login") or "")[:100],
                                "body": str(comment.get("body") or "")[:2000],
                                "created_at": comment.get("createdAt"), "url": comment.get("url"),
                                "diff_hunk": str(comment.get("diffHunk") or "")[:1000],
                                "in_reply_to_id": (comment.get("replyTo") or {}).get("databaseId"),
                            } for comment in ((row.get("comments") or {}).get("nodes") or [])[:1] if isinstance(comment, dict)],
                            "comments_truncated": ((row.get("comments") or {}).get("pageInfo") or {}).get("hasNextPage") is True,
                            "comments_next_cursor": (((row.get("comments") or {}).get("pageInfo") or {}).get("endCursor")
                                if ((row.get("comments") or {}).get("pageInfo") or {}).get("hasNextPage") is True else None),
                            "url": next((comment.get("url") for comment in ((row.get("comments") or {}).get("nodes") or []) if isinstance(comment, dict) and comment.get("url")), "https://github.com/" + repository + "/pull/" + str(pull_number)),
                        } for row in thread_nodes[:10]]
                        pagination = {
                            "page": 1, "per_page": 10, "has_more": has_more,
                            "next_cursor": next_cursor,
                        }
                    elif tool_name == "list_pull_review_thread_comments":
                        repository = _github_repo_name(payload.get("repository"))
                        pull_number = _github_resource_number(payload.get("pull_number"))
                        thread_id = _github_node_id(payload.get("thread_id"))
                        cursor = _github_cursor(payload.get("cursor"))
                        if cursor is None:
                            raise HTTPException(422, "cursor is required to continue a review thread", headers=_PRIVATE_HEADERS)
                        graphql_query = """
                            query($threadId: ID!, $after: String) {
                              node(id: $threadId) {
                                ... on PullRequestReviewThread {
                                  id isResolved isOutdated path line originalLine
                                  pullRequest { number repository { nameWithOwner } }
                                  comments(first: 8, after: $after) {
                                    nodes {
                                      databaseId author { login } body createdAt url diffHunk
                                      replyTo { databaseId }
                                    }
                                    pageInfo { hasNextPage endCursor }
                                  }
                                }
                              }
                            }
                        """
                        response = await github_request("POST", 
                            "https://api.github.com/graphql",
                            json={"query": graphql_query, "variables": {
                                "threadId": thread_id, "after": cursor,
                            }},
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        raw = response.json()
                        if not isinstance(raw, dict) or raw.get("errors"):
                            raise HTTPException(502, "GitHub review thread comments query failed", headers=_PRIVATE_HEADERS)
                        thread = (raw.get("data") or {}).get("node")
                        parent = (thread or {}).get("pullRequest") or {}
                        parent_repository = ((parent.get("repository") or {}).get("nameWithOwner") or "")
                        if (not isinstance(thread, dict) or thread.get("id") != thread_id
                            or parent_repository.lower() != repository.lower()
                            or parent.get("number") != pull_number):
                            raise HTTPException(404, "GitHub review thread not found in this Pull Request", headers=_PRIVATE_HEADERS)
                        comments_page = thread.get("comments") or {}
                        if not isinstance(comments_page, dict):
                            raise HTTPException(502, "Invalid GitHub review thread comments response", headers=_PRIVATE_HEADERS)
                        comments = comments_page.get("nodes")
                        page_info = comments_page.get("pageInfo")
                        if (not isinstance(comments, list) or not isinstance(page_info, dict)
                                or type(page_info.get("hasNextPage")) is not bool):
                            raise HTTPException(502, "Invalid GitHub review thread comments pagination", headers=_PRIVATE_HEADERS)
                        has_more = page_info.get("hasNextPage") is True
                        next_cursor = page_info.get("endCursor") if has_more else None
                        if has_more and (not isinstance(next_cursor, str) or not next_cursor
                                or len(next_cursor) > 1024
                                or any(ord(char) < 32 or ord(char) == 127 for char in next_cursor)):
                            raise HTTPException(502, "GitHub review thread comments page omitted its continuation cursor", headers=_PRIVATE_HEADERS)
                        data = [{
                            "repository": repository, "pull_number": pull_number,
                            "thread_id": thread_id,
                            "resolved": thread.get("isResolved") is True,
                            "outdated": thread.get("isOutdated") is True,
                            "path": str(thread.get("path") or "")[:500],
                            "line": thread.get("line"), "original_line": thread.get("originalLine"),
                            "comments": [{
                                "id": comment.get("databaseId"),
                                "author": str((comment.get("author") or {}).get("login") or "")[:100],
                                "body": str(comment.get("body") or "")[:4000],
                                "created_at": comment.get("createdAt"), "url": comment.get("url"),
                                "diff_hunk": str(comment.get("diffHunk") or "")[:1200],
                                "in_reply_to_id": (comment.get("replyTo") or {}).get("databaseId"),
                            } for comment in comments[:8] if isinstance(comment, dict)],
                            "comments_truncated": has_more,
                            "comments_next_cursor": next_cursor,
                            "url": next((comment.get("url") for comment in comments if isinstance(comment, dict) and comment.get("url")),
                                "https://github.com/" + repository + "/pull/" + str(pull_number)),
                        }]
                        pagination = {
                            "page": 1, "per_page": 8, "has_more": has_more,
                            "next_cursor": next_cursor,
                        }
                    elif tool_name == "get_file_contents":
                        repository = _github_repo_name(payload.get("repository"))
                        path, encoded_path = _github_file_path(payload.get("path"))
                        ref = _github_ref(payload.get("ref"))
                        params = {"ref": ref} if ref else None
                        response = await github_request("GET", 
                            "https://api.github.com/repos/" + repository + "/contents/" + encoded_path,
                            params=params,
                            headers=github_headers,
                        )
                        response.raise_for_status()
                        row = response.json()
                        if not isinstance(row, dict) or row.get("type") != "file":
                            raise HTTPException(422, "path must identify one repository file", headers=_PRIVATE_HEADERS)
                        size = row.get("size")
                        encoded_content = row.get("content")
                        if type(size) is not int or size > 1_000_000 or not isinstance(encoded_content, str):
                            raise HTTPException(413, "GitHub file is too large or cannot be read through the contents API", headers=_PRIVATE_HEADERS)
                        decoded = base64.b64decode("".join(encoded_content.split()))
                        try:
                            text_content = decoded.decode("utf-8")
                        except UnicodeDecodeError as exc:
                            raise HTTPException(422, "Only UTF-8 text files can be read by the GitHub plugin", headers=_PRIVATE_HEADERS) from exc
                        if "\x00" in text_content:
                            raise HTTPException(422, "Binary files are not supported by the GitHub text reader", headers=_PRIVATE_HEADERS)
                        data = [{
                            "repository": repository, "path": path,
                            "url": row.get("html_url"), "sha": str(row.get("sha") or "")[:40],
                            "size": size, "content": text_content[:24000],
                            "truncated": len(text_content) > 24000,
                        }]
                    elif tool_name in _GITHUB_WRITE_TOOLS:
                        repository = _github_repo_name(payload.get("repository"))
                        # PR metadata/state changes have finer GitHub role permissions than
                        # code writes: Triage can close/reopen PRs and Moderate can edit
                        # titles/bodies without repository push access. Keep OAuth, identity,
                        # visibility and archive checks here, then let GitHub authorize the
                        # exact PATCH fields. File/branch/PR-create/merge writes still require push.
                        require_repository_push = tool_name != "update_pull_request"
                        if tool_name == "create_pull_request" and payload.get("head_repo") is not None:
                            # A fork PR needs read access to the base repository and push
                            # access to the fork that owns the head branch, not push on base.
                            require_repository_push = False
                        metadata = await github_write_context(
                            repository, require_push=require_repository_push,
                        )
                        default_branch = metadata.get("default_branch")
                        if default_branch:
                            default_branch = _github_branch_name(default_branch, "default_branch")
                        branch = (
                            _github_branch_name(payload.get("branch"))
                            if payload.get("branch") is not None else None
                        )
                        write_url = "https://api.github.com/repos/" + repository

                        async def github_write_readback(
                            url: str, *, params: dict[str, Any] | None = None,
                            expected_status: int = 200,
                        ) -> dict[str, Any] | None:
                            """Confirm a successful write without replaying it on an uncertain readback."""
                            try:
                                response = await github_request(
                                    "GET", url, params=params, headers=github_headers,
                                )
                            except HTTPException as exc:
                                detail = str(exc.detail or "")
                                if "授权已失效" in detail or "授权已过期" in detail:
                                    raise
                                raise HTTPException(
                                    409,
                                    "GitHub 已接受写入请求，但回读验证无法完成；请先重新读取目标状态，确认实际结果后再操作，禁止盲目重试",
                                    headers=_PRIVATE_HEADERS,
                                ) from exc
                            except (httpx.HTTPError, ValueError) as exc:
                                raise HTTPException(
                                    409,
                                    "GitHub 已接受写入请求，但回读验证无法完成；请先重新读取目标状态，确认实际结果后再操作，禁止盲目重试",
                                    headers=_PRIVATE_HEADERS,
                                ) from exc
                            status = getattr(response, "status_code", 0)
                            if status != expected_status:
                                raise HTTPException(
                                    409,
                                    f"GitHub 已接受写入请求，但回读验证未确认（HTTP {status}）；请先重新读取目标状态，确认实际结果后再操作，禁止盲目重试",
                                    headers=_PRIVATE_HEADERS,
                                )
                            if expected_status == 404:
                                return None
                            try:
                                row = response.json()
                            except (ValueError, AttributeError) as exc:
                                raise HTTPException(
                                    409, "GitHub 已接受写入请求，但回读验证返回了无效数据；请先重新读取目标状态，不要盲目重试",
                                    headers=_PRIVATE_HEADERS,
                                ) from exc
                            if not isinstance(row, dict):
                                raise HTTPException(
                                    409, "GitHub 已接受写入请求，但回读验证返回的数据格式无效；请先重新读取目标状态，不要盲目重试",
                                    headers=_PRIVATE_HEADERS,
                                )
                            return row

                        async def github_resolve_file_content() -> bytes:
                            """Resolve inline UTF-8 text or a user-owned staged binary asset."""
                            content = payload.get("content")
                            file_id = payload.get("file_id")
                            if isinstance(content, str) and file_id is None:
                                if "\x00" in content or len(content.encode("utf-8")) > 512 * 1024:
                                    raise HTTPException(422, "content must be UTF-8 text up to 512 KiB; use an owned file_id for larger or binary assets", headers=_PRIVATE_HEADERS)
                                return content.encode("utf-8")
                            if content is not None or not isinstance(file_id, str) or not re.fullmatch(
                                r"(?:file_[A-Za-z0-9_-]{8,100}|gen_[A-Za-z0-9]{8,64})", file_id,
                            ):
                                raise HTTPException(422, "provide exactly one valid UTF-8 content or owned file_id", headers=_PRIVATE_HEADERS)
                            accounts = getattr(app.state, "user_accounts", None)
                            if accounts is None:
                                raise HTTPException(503, "文件所有权服务暂时不可用", headers=_PRIVATE_HEADERS)
                            if file_id.startswith("file_"):
                                file_store = getattr(app.state, "file_store", None)
                                item = file_store.get(file_id) if file_store is not None else None
                                if (item is None or not accounts.owns_key(user_id, str(item.owner_key_id or ""))):
                                    raise HTTPException(404, "附件不存在或不属于当前用户", headers=_PRIVATE_HEADERS)
                                try:
                                    _, data = await asyncio.to_thread(file_store.read, file_id)
                                except KeyError as exc:
                                    raise HTTPException(404, "附件内容不存在", headers=_PRIVATE_HEADERS) from exc
                                except OSError as exc:
                                    raise HTTPException(503, "附件内容完整性校验失败或暂时不可用", headers=_PRIVATE_HEADERS) from exc
                                configured_limit = int(getattr(file_store, "max_file_bytes", _GITHUB_MAX_ASSET_BYTES))
                                limit = min(_GITHUB_MAX_ASSET_BYTES, max(1, configured_limit))
                            else:
                                archive = getattr(app.state, "generated_files", None)
                                if archive is None:
                                    raise HTTPException(503, "生成文件存储服务暂时不可用", headers=_PRIVATE_HEADERS)
                                try:
                                    data, _mime, _filename = await asyncio.to_thread(
                                        archive.read_owned, file_id, accounts.key_ids(user_id),
                                    )
                                except KeyError as exc:
                                    raise HTTPException(404, "生成文件不存在或不属于当前用户", headers=_PRIVATE_HEADERS) from exc
                                except (OSError, ValueError) as exc:
                                    raise HTTPException(503, "生成文件完整性校验失败或暂时不可用", headers=_PRIVATE_HEADERS) from exc
                                limit = _GITHUB_MAX_ASSET_BYTES
                            if not data or len(data) > limit:
                                raise HTTPException(413, f"GitHub 单文件资产超过当前安全上限 {limit // (1024 * 1024)} MiB", headers=_PRIVATE_HEADERS)
                            return data

                        async def github_verify_file_contents(
                            encoded_path: str, target_branch: str, expected_content: bytes, expected_sha: str,
                        ) -> None:
                            row = await github_write_readback(
                                write_url + "/contents/" + encoded_path,
                                params={"ref": target_branch},
                            )
                            encoded_content = row.get("content") if isinstance(row, dict) else None
                            expected_blob_sha = hashlib.sha1(
                                b"blob " + str(len(expected_content)).encode("ascii") + b"\x00" + expected_content
                            ).hexdigest()
                            returned_sha = str(row.get("sha") or "").lower() if isinstance(row, dict) else ""
                            returned_size = row.get("size") if isinstance(row, dict) else None
                            if (not isinstance(row, dict) or row.get("type") != "file"
                                    or (returned_size is not None and (
                                        type(returned_size) is not int or returned_size != len(expected_content)
                                    ))
                                    or (returned_size is None and len(expected_content) > 1_000_000)
                                    or returned_sha != expected_sha.lower()):
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但回读内容或 Blob SHA 不一致（或文件大小不一致）；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )
                            if isinstance(encoded_content, str) and encoded_content.strip():
                                try:
                                    decoded_content = base64.b64decode("".join(encoded_content.split()), validate=True)
                                except (ValueError, TypeError) as exc:
                                    raise HTTPException(
                                        409, "GitHub 已返回文件写入结果，但回读内容无法解码；请先核对仓库状态，不要重复提交",
                                        headers=_PRIVATE_HEADERS,
                                    ) from exc
                                if decoded_content != expected_content:
                                    raise HTTPException(
                                        409, "GitHub 已返回文件写入结果，但回读内容或 Blob SHA 不一致；请先核对仓库状态，不要重复提交",
                                        headers=_PRIVATE_HEADERS,
                                    )
                            elif len(expected_content) <= 1_000_000 or returned_sha != expected_blob_sha:
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但回读未提供足够的文件内容或 Git Blob SHA 证据；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )

                        async def github_verify_commit_file(
                            commit_sha: str, path: str, *, expected_status: str,
                            expected_blob_sha: str | None = None,
                        ) -> None:
                            """Read the created commit back and verify its exact file entry."""
                            row = await github_write_readback(write_url + "/commits/" + commit_sha)
                            returned_sha = str(row.get("sha") or "")
                            if returned_sha.lower() != commit_sha.lower():
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但 Commit 回读 SHA 不一致；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )
                            files = row.get("files")
                            if not isinstance(files, list):
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但 Commit 回读缺少文件清单；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )
                            matches = [
                                item for item in files
                                if isinstance(item, dict) and item.get("filename") == path
                            ]
                            if len(matches) != 1:
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但 Commit 回读未唯一匹配目标文件；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )
                            file_row = matches[0]
                            if file_row.get("status") != expected_status:
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但 Commit 中的文件变更类型不一致；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )
                            if (expected_blob_sha is not None
                                    and str(file_row.get("sha") or "").lower() != expected_blob_sha.lower()):
                                raise HTTPException(
                                    409, "GitHub 已返回文件写入结果，但 Commit 中的 Blob SHA 与文件回读不一致；请先核对仓库状态，不要重复提交",
                                    headers=_PRIVATE_HEADERS,
                                )

                        if tool_name == "create_file":
                            path, encoded_path = _github_file_path(payload.get("path"))
                            expected_content = await github_resolve_file_content()
                            message = _github_commit_message(payload.get("message"))
                            body = {
                                "message": message,
                                "content": base64.b64encode(expected_content).decode("ascii"),
                            }
                            if branch:
                                body["branch"] = branch
                            response = await github_write_request(
                                "PUT", write_url + "/contents/" + encoded_path,
                                json=body, headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            commit = raw.get("commit") if isinstance(raw, dict) else {}
                            file_row = raw.get("content") if isinstance(raw, dict) else {}
                            commit_sha = str((commit or {}).get("sha") or "")
                            content_sha = str((file_row or {}).get("sha") or "")
                            if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha) or not re.fullmatch(r"[0-9a-fA-F]{40}", content_sha):
                                raise HTTPException(502, "GitHub 未返回可验证的文件提交 SHA", headers=_PRIVATE_HEADERS)
                            target_branch = branch or default_branch
                            if not target_branch:
                                raise HTTPException(409, "GitHub 未返回有效默认分支，无法验证文件写入目标", headers=_PRIVATE_HEADERS)
                            await github_verify_file_contents(encoded_path, target_branch, expected_content, content_sha)
                            await github_verify_commit_file(
                                commit_sha, path, expected_status="added", expected_blob_sha=content_sha,
                            )
                            data = [{
                                "operation": "created", "repository": repository, "path": path,
                                "branch": target_branch, "commit_sha": commit_sha,
                                "content_sha": content_sha, "size": len(expected_content),
                                "sha256": hashlib.sha256(expected_content).hexdigest(),
                                "readback_verified": True,
                                "url": "https://github.com/" + repository + "/blob/" + quote(target_branch, safe="/") + "/" + encoded_path,
                            }]
                        elif tool_name == "update_file":
                            path, encoded_path = _github_file_path(payload.get("path"))
                            expected_content = await github_resolve_file_content()
                            message = _github_commit_message(payload.get("message"))
                            sha = _github_blob_sha(payload.get("sha"))
                            body = {
                                "message": message, "content": base64.b64encode(expected_content).decode("ascii"),
                                "sha": sha,
                            }
                            if branch:
                                body["branch"] = branch
                            response = await github_write_request(
                                "PUT", write_url + "/contents/" + encoded_path,
                                json=body, headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            commit = raw.get("commit") if isinstance(raw, dict) else {}
                            file_row = raw.get("content") if isinstance(raw, dict) else {}
                            commit_sha = str((commit or {}).get("sha") or "")
                            content_sha = str((file_row or {}).get("sha") or "")
                            if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha) or not re.fullmatch(r"[0-9a-fA-F]{40}", content_sha):
                                raise HTTPException(502, "GitHub 未返回可验证的文件提交 SHA", headers=_PRIVATE_HEADERS)
                            target_branch = branch or default_branch
                            if not target_branch:
                                raise HTTPException(409, "GitHub 未返回有效默认分支，无法验证文件写入目标", headers=_PRIVATE_HEADERS)
                            await github_verify_file_contents(encoded_path, target_branch, expected_content, content_sha)
                            await github_verify_commit_file(
                                commit_sha, path, expected_status="modified", expected_blob_sha=content_sha,
                            )
                            data = [{
                                "operation": "updated", "repository": repository, "path": path,
                                "branch": target_branch, "commit_sha": commit_sha,
                                "content_sha": content_sha, "size": len(expected_content),
                                "sha256": hashlib.sha256(expected_content).hexdigest(),
                                "readback_verified": True,
                                "url": "https://github.com/" + repository + "/blob/" + quote(target_branch, safe="/") + "/" + encoded_path,
                            }]
                        elif tool_name == "delete_file":
                            path, encoded_path = _github_file_path(payload.get("path"))
                            message = _github_commit_message(payload.get("message"))
                            sha = _github_blob_sha(payload.get("sha"))
                            body = {"message": message, "sha": sha}
                            if branch:
                                body["branch"] = branch
                            response = await github_write_request(
                                "DELETE", write_url + "/contents/" + encoded_path,
                                json=body, headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            commit = raw.get("commit") if isinstance(raw, dict) else {}
                            commit_sha = str((commit or {}).get("sha") or "")
                            if not re.fullmatch(r"[0-9a-fA-F]{40}", commit_sha):
                                raise HTTPException(502, "GitHub 未返回可验证的删除提交 SHA", headers=_PRIVATE_HEADERS)
                            target_branch = branch or default_branch
                            if not target_branch:
                                raise HTTPException(409, "GitHub 未返回有效默认分支，无法验证文件删除目标", headers=_PRIVATE_HEADERS)
                            await github_write_readback(
                                write_url + "/contents/" + encoded_path,
                                params={"ref": target_branch}, expected_status=404,
                            )
                            await github_verify_commit_file(
                                commit_sha, path, expected_status="removed",
                            )
                            data = [{
                                "operation": "deleted", "repository": repository, "path": path,
                                "branch": target_branch, "commit_sha": commit_sha,
                                "content_sha": "", "readback_verified": True,
                                "url": "https://github.com/" + repository,
                            }]
                        elif tool_name == "create_branch":
                            new_branch = _github_branch_name(payload.get("branch"))
                            base_ref = _github_branch_name(payload.get("base_ref") or default_branch, "base_ref")
                            ref_url = write_url + "/git/ref/heads/" + quote(base_ref, safe="/")
                            base_response = await github_request("GET", ref_url, headers=github_headers)
                            base_response.raise_for_status()
                            base_row = base_response.json()
                            base_sha = str(((base_row.get("object") or {}).get("sha")) if isinstance(base_row, dict) else "")
                            if not re.fullmatch(r"[0-9a-fA-F]{40}", base_sha):
                                raise HTTPException(502, "GitHub 基础分支未返回有效 Commit SHA", headers=_PRIVATE_HEADERS)
                            response = await github_write_request(
                                "POST", write_url + "/git/refs",
                                json={"ref": "refs/heads/" + new_branch, "sha": base_sha},
                                headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            created_ref = str(raw.get("ref") or "") if isinstance(raw, dict) else ""
                            if created_ref != "refs/heads/" + new_branch:
                                raise HTTPException(502, "GitHub 未确认创建目标分支", headers=_PRIVATE_HEADERS)
                            verified_ref = await github_write_readback(
                                write_url + "/git/ref/heads/" + quote(new_branch, safe="/"),
                            )
                            verified_object = verified_ref.get("object") or {}
                            verified_sha = str(verified_object.get("sha") or "") if isinstance(verified_object, dict) else ""
                            if verified_ref.get("ref") != created_ref or verified_sha.lower() != base_sha.lower():
                                raise HTTPException(
                                    409, "GitHub 已返回分支创建结果，但回读分支 SHA 不一致；请先核对仓库状态，不要重复创建",
                                    headers=_PRIVATE_HEADERS,
                                )
                            data = [{
                                "operation": "created_branch", "repository": repository,
                                "branch": new_branch, "base_ref": base_ref, "base_sha": base_sha,
                                "readback_verified": True,
                                "url": "https://github.com/" + repository + "/tree/" + quote(new_branch, safe="/"),
                            }]
                        elif tool_name == "create_pull_request":
                            title = payload.get("title")
                            head_branch = _github_branch_name(payload.get("head"), "head")
                            base = _github_branch_name(payload.get("base"), "base")
                            body_text = payload.get("body", "")
                            draft = payload.get("draft", False)
                            head_repo = (
                                _github_repo_name(payload.get("head_repo"))
                                if payload.get("head_repo") is not None else None
                            )
                            if not isinstance(title, str) or not title.strip() or len(title.strip()) > 256:
                                raise HTTPException(422, "title must contain 1-256 characters", headers=_PRIVATE_HEADERS)
                            if not isinstance(body_text, str) or len(body_text) > 20000 or type(draft) is not bool:
                                raise HTTPException(422, "body or draft value is invalid", headers=_PRIVATE_HEADERS)
                            api_head = head_branch
                            request_body = {
                                "title": title.strip(), "head": api_head, "base": base,
                                "body": body_text, "draft": draft,
                            }
                            if head_repo:
                                if head_repo.lower() == repository.lower():
                                    raise HTTPException(422, "head_repo must be different from the base repository", headers=_PRIVATE_HEADERS)
                                head_metadata = await github_write_context(head_repo, require_push=True)
                                if head_metadata.get("fork") is not True:
                                    raise HTTPException(422, "head_repo must be a GitHub fork repository", headers=_PRIVATE_HEADERS)

                                def _github_fork_network_root(row: dict[str, Any], fallback: str) -> str:
                                    for key in ("source", "parent"):
                                        candidate = row.get(key)
                                        if isinstance(candidate, dict):
                                            full_name = str(candidate.get("full_name") or "").strip()
                                            if _GITHUB_REPO.fullmatch(full_name):
                                                return full_name.lower()
                                    full_name = str(row.get("full_name") or "").strip()
                                    return (full_name if _GITHUB_REPO.fullmatch(full_name) else fallback).lower()

                                if _github_fork_network_root(head_metadata, head_repo) != _github_fork_network_root(metadata, repository):
                                    raise HTTPException(422, "head_repo 与目标仓库不属于同一 GitHub Fork 网络，已拒绝创建 PR", headers=_PRIVATE_HEADERS)
                                head_owner = head_repo.split("/", 1)[0]
                                api_head = head_owner + ":" + head_branch
                                request_body["head"] = api_head
                                request_body["head_repo"] = head_repo
                            response = await github_write_request(
                                "POST", write_url + "/pulls",
                                json=request_body,
                                headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            number = raw.get("number") if isinstance(raw, dict) else None
                            url = raw.get("html_url") if isinstance(raw, dict) else None
                            if type(number) is not int or number < 1 or not isinstance(url, str) or not url.startswith("https://github.com/"):
                                raise HTTPException(502, "GitHub 未返回可验证的 Pull Request", headers=_PRIVATE_HEADERS)
                            verified_pr = await github_write_readback(write_url + "/pulls/" + str(number))
                            verified_head = verified_pr.get("head") or {}
                            verified_base = verified_pr.get("base") or {}
                            verified_head_repo = verified_head.get("repo") if isinstance(verified_head, dict) else None
                            verified_base_repo = verified_base.get("repo") if isinstance(verified_base, dict) else None
                            expected_head_repo = head_repo or repository
                            actual_head_repo = (
                                str(verified_head_repo.get("full_name") or "").strip()
                                if isinstance(verified_head_repo, dict) else ""
                            )
                            actual_base_repo = (
                                str(verified_base_repo.get("full_name") or "").strip()
                                if isinstance(verified_base_repo, dict) else ""
                            )
                            if (verified_pr.get("state") != "open"
                                    or not isinstance(verified_head, dict) or verified_head.get("ref") != head_branch
                                    or actual_head_repo.lower() != expected_head_repo.lower()
                                    or not isinstance(verified_base, dict) or verified_base.get("ref") != base
                                    or actual_base_repo.lower() != repository.lower()
                                    or verified_pr.get("draft") is not draft):
                                raise HTTPException(
                                    409, "GitHub 已返回 PR 创建结果，但回读的状态、仓库或分支信息不一致；请先核对仓库状态，不要重复创建",
                                    headers=_PRIVATE_HEADERS,
                                )
                            data = [{
                                "operation": "created_pull_request", "repository": repository,
                                "number": number, "title": str(verified_pr.get("title") or title.strip())[:256],
                                "state": str(verified_pr.get("state") or ""), "draft": verified_pr.get("draft") is True,
                                "head": head_branch, "head_repo": expected_head_repo,
                                "base": base, "readback_verified": True, "url": url,
                            }]
                        elif tool_name == "update_pull_request":
                            pull_number = _github_resource_number(payload.get("pull_number"))
                            patch: dict[str, Any] = {}
                            if "title" in payload:
                                title = payload.get("title")
                                if not isinstance(title, str) or not title.strip() or len(title.strip()) > 256:
                                    raise HTTPException(422, "title must contain 1-256 characters", headers=_PRIVATE_HEADERS)
                                patch["title"] = title.strip()
                            if "body" in payload:
                                body_text = payload.get("body")
                                if not isinstance(body_text, str) or len(body_text) > 20000:
                                    raise HTTPException(422, "body must be UTF-8 text up to 20,000 characters", headers=_PRIVATE_HEADERS)
                                patch["body"] = body_text
                            if "state" in payload:
                                state_value = payload.get("state")
                                if not isinstance(state_value, str) or state_value not in {"open", "closed"}:
                                    raise HTTPException(422, "state must be open or closed", headers=_PRIVATE_HEADERS)
                                patch["state"] = state_value
                            if "base" in payload:
                                patch["base"] = _github_branch_name(payload.get("base"), "base")
                            if "maintainer_can_modify" in payload:
                                maintainer_can_modify = payload.get("maintainer_can_modify")
                                if type(maintainer_can_modify) is not bool:
                                    raise HTTPException(422, "maintainer_can_modify must be a boolean", headers=_PRIVATE_HEADERS)
                                patch["maintainer_can_modify"] = maintainer_can_modify
                            if not patch:
                                raise HTTPException(422, "at least one PR field must be supplied for update", headers=_PRIVATE_HEADERS)
                            pull_url = write_url + "/pulls/" + str(pull_number)
                            current_response = await github_request("GET", pull_url, headers=github_headers)
                            current_response.raise_for_status()
                            current_pr = current_response.json()
                            if not isinstance(current_pr, dict) or current_pr.get("number") != pull_number:
                                raise HTTPException(502, "GitHub 未返回可验证的目标 Pull Request", headers=_PRIVATE_HEADERS)
                            if patch.get("state") == "open" and current_pr.get("merged") is True:
                                raise HTTPException(409, "已经合并的 Pull Request 不能重新打开", headers=_PRIVATE_HEADERS)
                            response = await github_write_request(
                                "PATCH", pull_url, json=patch, headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            if not isinstance(raw, dict) or raw.get("number") != pull_number:
                                raise HTTPException(502, "GitHub 未返回可验证的 PR 修改结果", headers=_PRIVATE_HEADERS)
                            verified_pr = await github_write_readback(pull_url)
                            verified_base = verified_pr.get("base") or {}
                            checks_match = (
                                verified_pr.get("number") == pull_number
                                and verified_pr.get("state") == patch.get("state", current_pr.get("state"))
                                and ("title" not in patch or verified_pr.get("title") == patch["title"])
                                and ("body" not in patch or str(verified_pr.get("body") or "") == patch["body"])
                                and ("base" not in patch or (
                                    isinstance(verified_base, dict) and verified_base.get("ref") == patch["base"]
                                ))
                                and ("maintainer_can_modify" not in patch
                                     or verified_pr.get("maintainer_can_modify") is patch["maintainer_can_modify"])
                            )
                            if not checks_match:
                                raise HTTPException(
                                    409, "GitHub 已返回 PR 修改结果，但回读字段不一致；请先核对 PR 状态，不要盲目重复修改",
                                    headers=_PRIVATE_HEADERS,
                                )
                            verified_head = verified_pr.get("head") or {}
                            verified_base = verified_pr.get("base") or {}
                            url = str(verified_pr.get("html_url") or raw.get("html_url") or "")
                            if not url.startswith("https://github.com/"):
                                url = "https://github.com/" + repository + "/pull/" + str(pull_number)
                            data = [{
                                "operation": "updated_pull_request", "repository": repository,
                                "number": pull_number, "title": str(verified_pr.get("title") or "")[:256],
                                "state": str(verified_pr.get("state") or "")[:40],
                                "draft": verified_pr.get("draft") is True,
                                "head": str(verified_head.get("ref") or "") if isinstance(verified_head, dict) else "",
                                "base": str(verified_base.get("ref") or "") if isinstance(verified_base, dict) else "",
                                "readback_verified": True, "url": url,
                            }]
                        elif tool_name == "merge_pull_request":
                            pull_number = _github_resource_number(payload.get("pull_number"))
                            merge_method = payload.get("merge_method", "merge")
                            commit_title = payload.get("commit_title")
                            commit_message = payload.get("commit_message")
                            if merge_method not in {"merge", "squash", "rebase"}:
                                raise HTTPException(422, "merge_method must be merge, squash or rebase", headers=_PRIVATE_HEADERS)
                            if commit_title is not None and (not isinstance(commit_title, str) or len(commit_title) > 256):
                                raise HTTPException(422, "commit_title is invalid", headers=_PRIVATE_HEADERS)
                            if commit_message is not None and (not isinstance(commit_message, str) or len(commit_message) > 20000):
                                raise HTTPException(422, "commit_message is invalid", headers=_PRIVATE_HEADERS)
                            pull_response = await github_request(
                                "GET", write_url + "/pulls/" + str(pull_number), headers=github_headers,
                            )
                            pull_response.raise_for_status()
                            pull_row = pull_response.json()
                            if not isinstance(pull_row, dict) or pull_row.get("state") != "open" or pull_row.get("merged") is True:
                                raise HTTPException(409, "Pull Request 已关闭或已经合并，拒绝重复合并", headers=_PRIVATE_HEADERS)
                            if pull_row.get("mergeable") is not True:
                                raise HTTPException(409, "GitHub 尚未确认 Pull Request 可合并；请稍后重新读取状态后再试", headers=_PRIVATE_HEADERS)
                            head_row = pull_row.get("head")
                            head_sha = str(head_row.get("sha") or "") if isinstance(head_row, dict) else ""
                            if not re.fullmatch(r"[0-9a-fA-F]{40}", head_sha):
                                raise HTTPException(502, "GitHub 未返回有效的 Pull Request head SHA，已拒绝合并", headers=_PRIVATE_HEADERS)
                            merge_body = {"merge_method": merge_method, "sha": head_sha}
                            if commit_title is not None:
                                merge_body["commit_title"] = commit_title
                            if commit_message is not None:
                                merge_body["commit_message"] = commit_message
                            response = await github_write_request(
                                "PUT", write_url + "/pulls/" + str(pull_number) + "/merge",
                                json=merge_body, headers=github_headers,
                            )
                            response.raise_for_status()
                            raw = response.json()
                            if not isinstance(raw, dict) or raw.get("merged") is not True:
                                raise HTTPException(409, "GitHub 未确认 Pull Request 已合并", headers=_PRIVATE_HEADERS)
                            merge_commit_sha = str(raw.get("sha") or "")
                            if not re.fullmatch(r"[0-9a-fA-F]{40}", merge_commit_sha):
                                raise HTTPException(409, "GitHub 已返回合并结果，但未提供有效 Merge Commit SHA；请先核对 PR 状态，不要重复合并", headers=_PRIVATE_HEADERS)
                            verified_pr = await github_write_readback(write_url + "/pulls/" + str(pull_number))
                            verified_merge_sha = str(verified_pr.get("merge_commit_sha") or "")
                            if (verified_pr.get("state") != "closed" or not verified_pr.get("merged_at")
                                    or verified_merge_sha.lower() != merge_commit_sha.lower()):
                                raise HTTPException(
                                    409, "GitHub 已返回 PR 合并结果，但回读状态或 Merge Commit SHA 不一致；请先核对仓库状态，不要重复合并",
                                    headers=_PRIVATE_HEADERS,
                                )
                            data = [{
                                "operation": "merged_pull_request", "repository": repository,
                                "pull_number": pull_number, "merge_method": merge_method,
                                "merge_commit_sha": merge_commit_sha, "readback_verified": True,
                                "message": str(raw.get("message") or "")[:500],
                                "url": "https://github.com/" + repository + "/pull/" + str(pull_number),
                            }]
                    else:
                        raise HTTPException(404, "Unsupported GitHub tool", headers=_PRIVATE_HEADERS)
                elif provider_id == "gmail" and tool_name == "search_messages":
                    query = str(payload.get("query") or "").strip()
                    if not query or len(query) > 500:
                        raise HTTPException(422, "query must contain 1-500 characters", headers=_PRIVATE_HEADERS)
                    response = await client.get(
                        "https://gmail.googleapis.com/gmail/v1/users/me/messages",
                        params={"q": query, "maxResults": 10},
                        headers={"Authorization": "Bearer " + token},
                    )
                    response.raise_for_status()
                    messages = response.json().get("messages") or []
                    data = []
                    for item in messages[:10]:
                        message_id = str(item.get("id") or "")
                        if not _GMAIL_ID.fullmatch(message_id):
                            continue
                        detail = await client.get(
                            "https://gmail.googleapis.com/gmail/v1/users/me/messages/" + message_id,
                            params={"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]},
                            headers={"Authorization": "Bearer " + token},
                        )
                        detail.raise_for_status()
                        message = detail.json()
                        message_payload = message.get("payload") or {}
                        message_headers = message_payload.get("headers") or []
                        headers = {
                            str(header.get("name") or "").lower(): str(header.get("value") or "")[:500]
                            for header in message_headers if isinstance(header, dict)
                        }
                        data.append({
                            "id": message_id, "thread_id": message.get("threadId"),
                            "subject": headers.get("subject", "(无主题)"),
                            "from": headers.get("from", ""), "date": headers.get("date", ""),
                            "snippet": str(message.get("snippet") or "")[:1200],
                        })
                elif provider_id == "gmail" and tool_name == "get_message":
                    message_id = str(payload.get("message_id") or "").strip()
                    if not _GMAIL_ID.fullmatch(message_id):
                        raise HTTPException(422, "message_id is invalid", headers=_PRIVATE_HEADERS)
                    response = await client.get(
                        "https://gmail.googleapis.com/gmail/v1/users/me/messages/" + message_id,
                        params={"format": "full"},
                        headers={"Authorization": "Bearer " + token},
                    )
                    response.raise_for_status()
                    message = response.json()
                    message_payload = message.get("payload") or {}
                    message_headers = message_payload.get("headers") or []
                    headers = {
                        str(header.get("name") or "").lower(): str(header.get("value") or "")[:500]
                        for header in message_headers if isinstance(header, dict)
                    }
                    data = [{
                        "id": message_id, "thread_id": message.get("threadId"),
                        "subject": headers.get("subject", "(无主题)"),
                        "from": headers.get("from", ""), "date": headers.get("date", ""),
                        "snippet": str(message.get("snippet") or "")[:1200],
                        "body_text": _gmail_body_text(message_payload),
                    }]
                elif provider_id == "slack" and tool_name == "search_messages":
                    query = payload.get("query")
                    query = query.strip() if isinstance(query, str) else ""
                    if not query or len(query) > 300:
                        raise HTTPException(422, "query must contain 1-300 characters", headers=_PRIVATE_HEADERS)
                    page = _github_page(payload.get("page"))
                    response = await client.get(
                        "https://slack.com/api/search.messages",
                        params={"query": query, "count": 10, "page": page, "sort": "timestamp", "sort_dir": "desc"},
                        headers={"Authorization": "Bearer " + token},
                    )
                    response.raise_for_status()
                    raw = _slack_response(response.json(), store, user_id)
                    envelope = raw.get("messages") or {}
                    matches = envelope.get("matches") or []
                    data = []
                    for row in matches[:10]:
                        if not isinstance(row, dict):
                            continue
                        channel = row.get("channel") or {}
                        data.append({
                            "channel_id": str(channel.get("id") or ""),
                            "channel": str(channel.get("name") or ""),
                            "text": str(row.get("text") or "")[:4000],
                            "user": str(row.get("user") or ""),
                            "username": str(row.get("username") or ""),
                            "ts": str(row.get("ts") or ""),
                            "thread_ts": str(row.get("thread_ts") or ""),
                            "reply_count": row.get("reply_count") if type(row.get("reply_count")) is int else 0,
                            "permalink": str(row.get("permalink") or ""),
                        })
                    page_info = envelope.get("pagination") or {}
                    page_count = page_info.get("page_count") if type(page_info.get("page_count")) is int else page
                    total_count = page_info.get("total_count") if type(page_info.get("total_count")) is int else None
                    pagination = {"page": page, "per_page": 10, "has_more": page < page_count,
                                  "total_count": total_count}
                elif provider_id == "slack" and tool_name == "get_thread":
                    channel = _slack_channel_id(payload.get("channel"))
                    timestamp = _slack_timestamp(payload.get("ts"))
                    cursor = _slack_cursor(payload.get("cursor"))
                    params = {"channel": channel, "ts": timestamp, "limit": 100}
                    if cursor:
                        params["cursor"] = cursor
                    response = await client.get(
                        "https://slack.com/api/conversations.replies",
                        params=params,
                        headers={"Authorization": "Bearer " + token},
                    )
                    response.raise_for_status()
                    raw = _slack_response(response.json(), store, user_id)
                    messages = raw.get("messages") or []
                    data = [{
                        "user": str(row.get("user") or ""),
                        "text": str(row.get("text") or "")[:4000],
                        "ts": str(row.get("ts") or ""),
                        "thread_ts": str(row.get("thread_ts") or ""),
                        "reply_count": row.get("reply_count") if type(row.get("reply_count")) is int else 0,
                        "subtype": str(row.get("subtype") or ""),
                    } for row in messages[:100] if isinstance(row, dict)]
                    next_cursor = str((raw.get("response_metadata") or {}).get("next_cursor") or "")
                    pagination = {"per_page": 100, "has_more": bool(next_cursor),
                                  "next_cursor": next_cursor or None}
                else:
                    raise HTTPException(404, "Unsupported plugin tool", headers=_PRIVATE_HEADERS)
    
        except httpx.HTTPStatusError as exc:
            if provider_id == "github":
                status = exc.response.status_code
                if status == 401:
                    # Provider credential failures must not be confused with the
                    # Web Chat account-session 401 handled by the browser shell.
                    # Remove the rejected credential so a page reload also offers
                    # the reconnect action instead of showing a stale connection.
                    store.disconnect(str(user["user_id"]), provider_id)
                    raise HTTPException(409, "GitHub 授权已失效，请重新连接账户", headers=_PRIVATE_HEADERS) from exc
                if status == 404:
                    raise HTTPException(404, "GitHub 未找到该资源，或当前账户无权访问", headers=_PRIVATE_HEADERS) from exc
                if status in {403, 429}:
                    headers = exc.response.headers
                    try:
                        provider_message = str(exc.response.json().get("message") or "").lower()
                    except (ValueError, AttributeError):
                        provider_message = ""
                    retry_after = headers.get("Retry-After")
                    rate_limited = (
                        status == 429 or headers.get("X-RateLimit-Remaining") == "0"
                        or bool(retry_after)
                        or "secondary rate limit" in provider_message
                        or "abuse detection" in provider_message
                    )
                    if rate_limited:
                        wait_seconds = None
                        if isinstance(retry_after, str) and retry_after.strip():
                            value = retry_after.strip()
                            if value.isdigit():
                                wait_seconds = min(3600, int(value))
                            else:
                                try:
                                    retry_at = parsedate_to_datetime(value)
                                    if retry_at.tzinfo is None:
                                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                                    wait_seconds = min(3600, max(1, int((retry_at - datetime.now(timezone.utc)).total_seconds())))
                                except (TypeError, ValueError, OverflowError):
                                    wait_seconds = None
                        if wait_seconds is None:
                            reset = headers.get("X-RateLimit-Reset")
                            if isinstance(reset, str) and reset.isdigit():
                                wait_seconds = min(3600, max(1, int(reset) - int(time.time())))
                        detail = "GitHub API 触发请求限流，请稍后重试"
                        if wait_seconds is not None:
                            detail += f"（建议等待 {wait_seconds} 秒）"
                        raise HTTPException(429, detail, headers={**_PRIVATE_HEADERS, **({"Retry-After": str(wait_seconds)} if wait_seconds is not None else {})}) from exc
                if status == 403:
                    detail = (
                        "GitHub 拒绝了本次 PR 修改：当前账户对所请求字段或状态没有足够的仓库角色权限，或仓库规则阻止操作"
                        if tool_name == "update_pull_request" else
                        "GitHub 拒绝了此操作，请检查账户权限、仓库 push 权限或 OAuth 授权范围"
                    )
                    raise HTTPException(403, detail, headers=_PRIVATE_HEADERS) from exc
                if status == 401:
                    raise HTTPException(409, "GitHub 授权已失效，请重新连接账户", headers=_PRIVATE_HEADERS) from exc
                if tool_name in _GITHUB_WRITE_TOOLS and status in {500, 502, 503, 504}:
                    raise HTTPException(
                        409, "GitHub 返回服务端错误，写入是否提交暂不能确认；请先重新读取文件、分支或 PR 状态，再决定是否重试",
                        headers=_PRIVATE_HEADERS,
                    ) from exc
                if status == 404:
                    raise HTTPException(404, "GitHub 仓库、文件、分支或 PR 不存在，或当前授权账户无权访问", headers=_PRIVATE_HEADERS) from exc
                if tool_name in _GITHUB_WRITE_TOOLS and status in {409, 422}:
                    raise HTTPException(
                        409, "GitHub 拒绝了本次写入：目标文件可能已变化、分支已存在或仓库规则阻止操作。请重新读取最新状态后再决定如何处理",
                        headers=_PRIVATE_HEADERS,
                    ) from exc
            elif provider_id == "gmail" and exc.response.status_code == 401:
                store.disconnect(str(user["user_id"]), provider_id)
                raise HTTPException(409, "Gmail 授权已失效，请重新连接账户", headers=_PRIVATE_HEADERS) from exc
            elif provider_id == "slack" and exc.response.status_code == 401:
                store.disconnect(str(user["user_id"]), provider_id)
                raise HTTPException(409, "Slack 授权已失效，请重新连接账户", headers=_PRIVATE_HEADERS) from exc
            elif provider_id == "slack" and exc.response.status_code == 429:
                raise HTTPException(429, "Slack API 请求过于频繁，请稍后重试", headers=_PRIVATE_HEADERS) from exc
            raise HTTPException(502, "插件服务暂时不可用，请稍后重试", headers=_PRIVATE_HEADERS) from exc
        except (httpx.HTTPError, ValueError, TypeError, AttributeError) as exc:
            raise HTTPException(502, "插件服务暂时不可用，请稍后重试", headers=_PRIVATE_HEADERS) from exc
        response_payload = {"provider": provider_id, "tool": tool_name, "data": data}
        if pagination is not None:
            response_payload["pagination"] = pagination
        if summary is not None:
            response_payload["summary"] = summary
        return JSONResponse(response_payload, headers=_PRIVATE_HEADERS)

    # Internal only; the scheduler supplies the authenticated account record
    # and rechecks the saved OAuth binding before and after dispatch.
    app.state.execute_plugin_provider_tool = execute_provider_tool
    app.state.plugin_connections_v1_installed = True
    app.state.plugin_connections_v1_version = 1
    return app
