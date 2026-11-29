#!/usr/bin/env bash
set -Eeuo pipefail
STATE_DIR="${DOT_BROWSER_STATE_DIR:-$HOME/.local/state/chat2api-dot/browser-profiles}"
KEY_FILE="${DOT_BROWSER_STATE_KEY_FILE:-$HOME/.config/chat2api-dot/browser-state.key}"
install -d -m 700 "$STATE_DIR" "$(dirname "$KEY_FILE")"
python3 - "$KEY_FILE" <<'PY'
import os, secrets, sys
path=sys.argv[1]
fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
try:
    data=secrets.token_bytes(32)
    view=memoryview(data)
    while view:
        view=view[os.write(fd,view):]
    os.fsync(fd)
finally:
    os.close(fd)
PY
chmod 700 "$STATE_DIR" "$(dirname "$KEY_FILE")"
chmod 600 "$KEY_FILE"
printf 'Export these runner settings (do not print or share the key):\n'
printf 'DOT_BROWSER_STATE_DIR=%s\n' "$STATE_DIR"
printf 'DOT_BROWSER_STATE_KEY_FILE=%s\n' "$KEY_FILE"
