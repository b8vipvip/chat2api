#!/usr/bin/env bash
# Keep OS packages and browser archives as separate bounded operations.
# No fallback browser, skipped dependency, or successful exit on exhaustion.
set -euo pipefail

retry_install() {
    local duration="$1" status=1 attempt
    shift
    for attempt in 1 2; do
        echo "Playwright setup attempt ${attempt}/2 (limit ${duration}): $*"
        if timeout --kill-after=15s "$duration" "$@"; then
            return 0
        else
            status=$?
        fi
        echo "Playwright setup attempt ${attempt}/2 failed (exit ${status})" >&2
        if [[ "$attempt" == 1 ]]; then
            sleep 5
        fi
    done
    return "$status"
}

case "${1:-}" in
    deps)
        retry_install 3m python -m playwright install-deps chromium firefox webkit
        ;;
    browsers)
        retry_install 4m python -m playwright install chromium firefox webkit
        ;;
    *)
        echo "Usage: $0 deps|browsers" >&2
        exit 2
        ;;
esac
