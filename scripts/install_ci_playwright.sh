#!/usr/bin/env bash
# Keep OS packages and browser archives as separate bounded operations.
# No fallback browser, skipped dependency, or successful exit on exhaustion.
set -euo pipefail

# Count only completed .deb archives already cached on this ephemeral runner.
# This is read-only and does not trust partial files or alter apt sources.
apt_archive_bytes() {
    local bytes
    bytes="$(find /var/cache/apt/archives -maxdepth 1 -type f -name '*.deb' -printf '%s\n' 2>/dev/null | awk '{ sum += $1 } END { printf "%.0f\n", sum }')" || return 1
    [[ "$bytes" =~ ^[0-9]+$ ]] || return 1
    printf '%s\n' "$bytes"
}

retry_install() {
    local duration="$1" elevation="$2" status=1 attempt max_attempts=2 before="" after=""
    shift 2
    local timeout_path
    timeout_path="$(command -v timeout)"
    local -a prefix=()
    if [[ "$elevation" == "root" && "$EUID" != "0" ]]; then
        # Elevate the timeout itself: timing out an unprivileged wrapper does
        # not reliably signal the privileged apt descendants spawned by sudo.
        prefix=(sudo -n --)
    fi
    for attempt in 1 2 3; do
        (( attempt <= max_attempts )) || break
        if [[ "$elevation" == "root" && "$attempt" == 2 ]]; then
            before="$(apt_archive_bytes)" || before=""
        fi
        echo "Playwright setup attempt ${attempt}/${max_attempts} (limit ${duration}): $*"
        if "${prefix[@]}" "$timeout_path" --kill-after=15s "$duration" "$@"; then
            return 0
        else
            status=$?
        fi
        echo "Playwright setup attempt ${attempt}/${max_attempts} failed (exit ${status})" >&2
        # A second normal timeout can interrupt a genuinely progressing
        # package transfer. Allow one more equally bounded attempt only
        # when completed archives grew by at least 1 MiB on this runner.
        # Other errors, stalled transfers, and browser downloads retain
        # their original two-attempt cap. No successful exit on exhaustion.
        if [[ "$elevation" == "root" && "$attempt" == 2 && "$status" == 124 && -n "$before" ]]; then
            after="$(apt_archive_bytes)" || after=""
            if [[ -n "$after" ]] && (( after - before >= 1048576 )); then
                max_attempts=3
                echo "APT completed archives grew by $((after - before)) bytes; permitting one final bounded dependency attempt." >&2
            fi
        fi
        if (( attempt < max_attempts )); then
            sleep 5
        fi
    done
    return "$status"
}

case "${1:-}" in
    deps)
        # The 30s lock wait is inside the 5m attempt, not additive.
        # The 3m cap repeatedly interrupted progressing apt downloads/unpack on
        # hosted runners. Keep two bounded attempts by default, with one progress-proven third
        # within the 30m job; never repair dpkg state or skip mandatory browser verification.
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
