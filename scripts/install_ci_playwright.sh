#!/usr/bin/env bash
# Keep OS packages and browser archives as separate bounded operations.
# No fallback browser, skipped dependency, or successful exit on exhaustion.
set -euo pipefail

retry_install() {
    local duration="$1" elevation="$2" status=1 attempt
    shift 2
    local timeout_path
    timeout_path="$(command -v timeout)"
    local -a prefix=()
    if [[ "$elevation" == "root" && "$EUID" != "0" ]]; then
        # Elevate the timeout itself: timing out an unprivileged wrapper does
        # not reliably signal the privileged apt descendants spawned by sudo.
        prefix=(sudo -n --)
    fi
    for attempt in 1 2; do
        echo "Playwright setup attempt ${attempt}/2 (limit ${duration}): $*"
        if "${prefix[@]}" "$timeout_path" --kill-after=15s "$duration" "$@"; then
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
        # The 30s lock wait is inside the 5m attempt, not additive.
        # The 3m cap repeatedly interrupted progressing apt downloads/unpack on
        # hosted runners. Keep two bounded attempts within the 30m job and
        # never repair dpkg state or skip mandatory browser verification.
        # Root timeout controls the same process group as the root apt work.
        script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
        python_path="$(command -v python)"
        retry_install 5m root "$python_path" -I "$script_dir/ci_playwright_deps_guard.py"
        ;;
    browsers)
        retry_install 4m user python -m playwright install chromium firefox webkit
        ;;
    *)
        echo "Usage: $0 deps|browsers" >&2
        exit 2
        ;;
esac
