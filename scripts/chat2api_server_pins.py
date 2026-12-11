#!/usr/bin/env python3
"""Immutable, checksum-verified server code snapshots backed by Git bundles."""
from __future__ import annotations
import argparse, hashlib, os, re, stat, subprocess, tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
try:
    from .chat2api_update_storage import open_private_file, read_json, validate_directory, write_json_atomic
except ImportError:
    from chat2api_update_storage import open_private_file, read_json, validate_directory, write_json_atomic

SCHEMA = "chat2api.server-pins/v1"
PIN_ID_RE = re.compile(r"^pin_[0-9a-f]{18}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,31}$")
MAX_PINS = 500
MAX_BUNDLE_BYTES = 2 * 1024 * 1024 * 1024

def _git(worktree: Path, *args: str, timeout: int = 300) -> str:
    result = subprocess.run(["git","-C",str(worktree),*args],capture_output=True,text=True,timeout=timeout,check=False)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout or "git command failed").strip()[-1200:])
    return result.stdout.strip()

def _pin_dir(data_dir: Path, *, create: bool = False) -> Path:
    validate_directory(data_dir)
    return validate_directory(Path(data_dir)/"server-pinned-releases",create=create,mode=0o700)

def _load_index(data_dir: Path) -> list[dict[str, Any]]:
    raw=read_json(Path(data_dir)/"server-pinned-releases.json")
    if not raw: return []
    if raw.get("schema")!=SCHEMA: raise ValueError("定版索引格式不受支持，拒绝覆盖现有数据")
    pins=raw.get("pins")
    if not isinstance(pins,list) or len(pins)>MAX_PINS: raise ValueError("定版索引损坏或记录数量超过安全上限")
    seen=set(); clean=[]
    for item in pins:
        if not isinstance(item,dict): raise ValueError("定版索引包含无效记录")
        pin_id=str(item.get("id") or "")
        if not PIN_ID_RE.fullmatch(pin_id) or pin_id in seen: raise ValueError("定版索引包含无效或重复 ID")
        seen.add(pin_id); clean.append(item)
    return clean

def _clean_name(value: str) -> str:
    return "".join(ch for ch in str(value or "") if ord(ch)>=32 and ord(ch)!=127).strip()[:80]

def create_pin(worktree: Path,data_dir: Path,*,pin_id: str,commit_sha: str,version: str,name: str="",kind: str="manual") -> dict[str,Any]:
    worktree=Path(worktree).resolve(); data_dir=Path(data_dir)
    if not PIN_ID_RE.fullmatch(pin_id): raise ValueError("Invalid pin ID")
    if not SHA_RE.fullmatch(commit_sha): raise ValueError("定版必须绑定完整的 40 位 Git Commit SHA")
    if not VERSION_RE.fullmatch(version or ""): raise ValueError("无效的服务端版本号")
    if kind not in {"manual","automatic-rollback"}: raise ValueError("Unsupported pin kind")
    _pin_dir(data_dir,create=True); pins=_load_index(data_dir)
    if len(pins)>=MAX_PINS: raise ValueError("定版记录已达到安全上限，请先清理旧备份")
    if any(item.get("id")==pin_id for item in pins): raise ValueError("定版 ID 已存在")
    _git(worktree,"cat-file","-e",f"{commit_sha}^{{commit}}")
    directory=_pin_dir(data_dir); final_path=directory/f"{pin_id}.bundle"
    if _removal_path(directory,pin_id).exists(): raise ValueError("定版 ID 已被移除，不得重复使用")
    if final_path.exists() or final_path.is_symlink(): raise RuntimeError("定版备份文件已存在，拒绝覆盖")
    fd,tmp_name=tempfile.mkstemp(prefix=f".{pin_id}.",suffix=".bundle.tmp",dir=directory); os.close(fd)
    temporary=Path(tmp_name)
    try:
        temporary_ref=f"refs/chat2api/server-pins/{pin_id}"
        _git(worktree,"update-ref",temporary_ref,commit_sha,"0"*40)
        try:
            _git(worktree,"bundle","create",str(temporary),temporary_ref)
        finally:
            _git(worktree,"update-ref","-d",temporary_ref,commit_sha)
        _git(worktree,"bundle","verify",str(temporary))
        heads=_git(worktree,"bundle","list-heads",str(temporary)).splitlines()
        if not any(line.split() and line.split()[0]==commit_sha for line in heads): raise RuntimeError("Git bundle 未包含请求的精确 Commit SHA")
        meta=temporary.lstat()
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1: raise RuntimeError("Git bundle 临时文件类型或链接数异常")
        if meta.st_size<=0 or meta.st_size>MAX_BUNDLE_BYTES: raise ValueError("Git bundle 大小超出安全范围")
        digest=hashlib.sha256(); fd=open_private_file(temporary,os.O_RDONLY)
        with os.fdopen(fd,"rb") as handle:
            while True:
                chunk=handle.read(1024*1024)
                if not chunk: break
                digest.update(chunk)
            os.fsync(handle.fileno())
        checksum=digest.hexdigest(); os.chmod(temporary,0o600); os.replace(temporary,final_path)
        dfd=os.open(directory,os.O_RDONLY|getattr(os,"O_DIRECTORY",0)|getattr(os,"O_NOFOLLOW",0))
        try: os.fsync(dfd)
        finally: os.close(dfd)
        created=datetime.now(timezone.utc).isoformat()
        safe_name=_clean_name(name) or f"{version} · {created[:19].replace('T',' ')} UTC"
        entry={"id":pin_id,"name":safe_name,"version":version,"commit":commit_sha,"created_at":created,
               "kind":kind,"bundle_file":final_path.name,"size_bytes":final_path.stat().st_size,
               "bundle_sha256":checksum,"verified":True,"verified_at":created}
        pins.append(entry); pins.sort(key=lambda item:str(item.get("created_at") or ""),reverse=True)
        write_json_atomic(data_dir/"server-pinned-releases.json",{"schema":SCHEMA,"pins":pins})
        return entry
    finally: temporary.unlink(missing_ok=True)

def verify_pin(worktree: Path,data_dir: Path,pin_id: str) -> dict[str,Any]:
    if not PIN_ID_RE.fullmatch(pin_id): raise ValueError("Invalid pin ID")
    worktree=Path(worktree).resolve(); data_dir=Path(data_dir); directory=_pin_dir(data_dir)
    matches=[item for item in _load_index(data_dir) if item.get("id")==pin_id]
    if len(matches)!=1: raise FileNotFoundError("找不到指定的定版记录")
    entry=matches[0]; expected_file=f"{pin_id}.bundle"
    if entry.get("bundle_file")!=expected_file: raise ValueError("定版记录的备份路径无效")
    sha=str(entry.get("commit") or ""); expected_hash=str(entry.get("bundle_sha256") or "")
    if not SHA_RE.fullmatch(sha) or not re.fullmatch(r"[0-9a-f]{64}",expected_hash): raise ValueError("定版记录缺少有效的 SHA 或 SHA-256")
    bundle=directory/expected_file; meta=bundle.lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink!=1: raise RuntimeError("定版备份必须是单链接普通文件（single-link regular file）")
    if meta.st_size<=0 or meta.st_size>MAX_BUNDLE_BYTES: raise ValueError("定版备份大小异常")
    digest=hashlib.sha256(); fd=open_private_file(bundle,os.O_RDONLY)
    with os.fdopen(fd,"rb") as handle:
        while True:
            chunk=handle.read(1024*1024)
            if not chunk: break
            digest.update(chunk)
    if digest.hexdigest()!=expected_hash or meta.st_size!=int(entry.get("size_bytes") or -1):
        raise RuntimeError("定版备份 SHA-256 或文件大小校验失败")
    _git(worktree,"bundle","verify",str(bundle))
    heads=_git(worktree,"bundle","list-heads",str(bundle)).splitlines()
    matching=[line.split() for line in heads if line.split() and line.split()[0]==sha]
    if len(matching)!=1 or len(matching[0])<2: raise RuntimeError("定版备份不包含索引声明的 Commit SHA")
    ref_name=matching[0][1]
    expected_ref=f"refs/chat2api/server-pins/{pin_id}"
    if ref_name!=expected_ref: raise RuntimeError("定版备份包含非预期 Git 引用")
    if ref_name.startswith("-") or any(ch.isspace() for ch in ref_name): raise RuntimeError("定版备份包含无效 Git 引用")
    try: _git(worktree,"cat-file","-e",f"{sha}^{{commit}}")
    except RuntimeError:
        _git(worktree,"fetch","--no-tags",str(bundle),ref_name)
        _git(worktree,"cat-file","-e",f"{sha}^{{commit}}")
    return entry

REMOVAL_SCHEMA = "chat2api.server-pin-removal/v1"


def _removal_path(directory: Path, pin_id: str) -> Path:
    return directory / f".remove-{pin_id}.json"


def _validate_removal(marker: dict[str, Any], pin_id: str) -> None:
    if (marker.get("schema") != REMOVAL_SCHEMA or marker.get("id") != pin_id
            or marker.get("bundle_file") != f"{pin_id}.bundle"
            or marker.get("status") not in {"pending", "completed"}):
        raise ValueError("定版移除事务记录无效")


def _validate_removable_bundle(bundle: Path) -> None:
    try:
        metadata = bundle.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise RuntimeError("定版备份必须是单链接普通文件")


def _finish_removal(data_dir: Path, directory: Path, marker: dict[str, Any]) -> dict[str, Any]:
    pin_id = str(marker.get("id") or "")
    if not PIN_ID_RE.fullmatch(pin_id):
        raise ValueError("Invalid pin ID")
    _validate_removal(marker, pin_id)
    if marker["status"] == "completed":
        return {"id": pin_id, "removed": True}
    pins = _load_index(data_dir)
    entry = next((item for item in pins if item["id"] == pin_id), None)
    if entry is not None and (entry.get("bundle_file") != marker["bundle_file"]
                              or entry.get("bundle_sha256") != marker.get("bundle_sha256")):
        raise ValueError("定版移除事务与现有索引不一致")
    bundle = directory / marker["bundle_file"]
    _validate_removable_bundle(bundle)
    if entry is not None:
        write_json_atomic(data_dir / "server-pinned-releases.json", {
            "schema": SCHEMA, "pins": [item for item in pins if item["id"] != pin_id]})
    bundle.unlink(missing_ok=True)
    dfd = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
    write_json_atomic(_removal_path(directory, pin_id), {
        **marker, "status": "completed", "completed_at": datetime.now(timezone.utc).isoformat()})
    return {"id": pin_id, "removed": True}


def recover_pending_removals(data_dir: Path) -> list[str]:
    """Only resume explicitly confirmed removals, never guess at orphan files."""
    data_dir = Path(data_dir)
    try:
        directory = _pin_dir(data_dir)
    except FileNotFoundError:
        return []
    recovered = []
    for path in sorted(directory.glob(".remove-pin_*.json")):
        pin_id = path.name[len(".remove-"):-len(".json")]
        if not PIN_ID_RE.fullmatch(pin_id):
            continue
        marker = read_json(path)
        _validate_removal(marker, pin_id)
        if marker["status"] == "pending":
            _finish_removal(data_dir, directory, marker)
            recovered.append(pin_id)
    return recovered


def remove_pin(data_dir: Path, pin_id: str) -> dict[str, Any]:
    if not PIN_ID_RE.fullmatch(pin_id):
        raise ValueError("Invalid pin ID")
    data_dir = Path(data_dir)
    directory = _pin_dir(data_dir)
    marker_path = _removal_path(directory, pin_id)
    marker = read_json(marker_path)
    if marker:
        _validate_removal(marker, pin_id)
        return _finish_removal(data_dir, directory, marker)
    pins = _load_index(data_dir)
    entry = next((item for item in pins if item["id"] == pin_id), None)
    if entry is None:
        raise FileNotFoundError("找不到指定的定版记录")
    expected = f"{pin_id}.bundle"
    if entry.get("bundle_file") != expected:
        raise ValueError("定版备份路径无效")
    _validate_removable_bundle(directory / expected)
    marker = {"schema": REMOVAL_SCHEMA, "id": pin_id, "bundle_file": expected,
              "bundle_sha256": entry.get("bundle_sha256"), "status": "pending",
              "created_at": datetime.now(timezone.utc).isoformat()}
    # The deletion intent is durable before either destructive step.
    write_json_atomic(marker_path, marker)
    return _finish_removal(data_dir, directory, marker)


def _main() -> int:
    parser=argparse.ArgumentParser(); commands=parser.add_subparsers(dest="command",required=True)
    create=commands.add_parser("create"); create.add_argument("--worktree",type=Path,required=True)
    create.add_argument("--data-dir",type=Path,required=True); create.add_argument("--pin-id",required=True)
    create.add_argument("--commit",required=True); create.add_argument("--version",required=True)
    create.add_argument("--name",default=""); create.add_argument("--kind",choices=("manual","automatic-rollback"),default="manual")
    verify=commands.add_parser("verify"); verify.add_argument("--worktree",type=Path,required=True)
    verify.add_argument("--data-dir",type=Path,required=True); verify.add_argument("--pin-id",required=True)
    remove=commands.add_parser('remove'); remove.add_argument('--data-dir',type=Path,required=True); remove.add_argument('--pin-id',required=True)
    recover=commands.add_parser("recover-removals"); recover.add_argument("--data-dir",type=Path,required=True)
    args=parser.parse_args()
    if args.command=="create":
        result=create_pin(args.worktree,args.data_dir,pin_id=args.pin_id,commit_sha=args.commit,version=args.version,name=args.name,kind=args.kind)
    elif args.command=='verify': result=verify_pin(args.worktree,args.data_dir,args.pin_id)
    elif args.command=='remove': result=remove_pin(args.data_dir,args.pin_id)
    else: result={'recovered':recover_pending_removals(args.data_dir)}
    import json
    print(json.dumps(result,ensure_ascii=False,sort_keys=True)); return 0

if __name__=="__main__":
    try: raise SystemExit(_main())
    except Exception as error:
        import sys
        print(f"chat2api server pins: {error}",file=sys.stderr,flush=True); raise SystemExit(1)
