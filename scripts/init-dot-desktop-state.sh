#!/usr/bin/env bash
set -Eeuo pipefail
STATE_DIR="${DOT_DESKTOP_STATE_DIR:-$HOME/.local/state/chat2api-dot/desktop-workspaces}"
KEY_FILE="${DOT_DESKTOP_STATE_KEY_FILE:-$HOME/.config/chat2api-dot/desktop-state.key}"
umask 077
python3 - "$STATE_DIR" "$KEY_FILE" <<'PY'
import os, secrets, stat, sys
from pathlib import Path
directory, key = map(Path, sys.argv[1:])
if not directory.is_absolute() or not key.is_absolute():
    raise SystemExit("Desktop state and key must use absolute paths")
def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info=path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077:
        raise SystemExit("Unsafe desktop state directory; correct ownership/permissions explicitly")
private_directory(directory)
private_directory(key.parent)
try:
    fd=os.open(key,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
except FileExistsError:
    fd=os.open(key,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o077 or info.st_size!=32:
            raise SystemExit("Existing desktop state key is unsafe or invalid")
    finally:
        os.close(fd)
else:
    try:
        view=memoryview(secrets.token_bytes(32))
        while view:
            view=view[os.write(fd,view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    dfd=os.open(key.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)
PY
printf 'Configure these runner settings (never disclose the key):\n'
printf 'DOT_DESKTOP_STATE_DIR=%s\n' "$STATE_DIR"
printf 'DOT_DESKTOP_STATE_KEY_FILE=%s\n' "$KEY_FILE"
