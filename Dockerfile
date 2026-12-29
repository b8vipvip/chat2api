# Use BuildKit's bundled Dockerfile frontend; do not fetch a frontend from Docker Hub.
ARG CHAT2API_NODE_BASE_IMAGE=public.ecr.aws/docker/library/node:22-alpine
ARG CHAT2API_PYTHON_BASE_IMAGE=public.ecr.aws/docker/library/python:3.12-slim

# KaTeX is pinned and packaged locally; Web Chat never loads math code/fonts
# from a third-party CDN at runtime.
FROM ${CHAT2API_NODE_BASE_IMAGE} AS katex-assets
WORKDIR /tmp/katex
RUN npm pack --ignore-scripts --silent katex@0.19.1 \
    && mkdir -p /tmp/package /out/fonts \
    && tar -xzf katex-0.19.1.tgz -C /tmp/package --strip-components=1 \
    && cp /tmp/package/dist/katex.min.js /out/katex.min.js \
    && cp /tmp/package/dist/katex-swap.min.css /out/katex.min.css \
    && cp -R /tmp/package/dist/fonts/. /out/fonts/ \
    && cp /tmp/package/LICENSE /out/LICENSE \
    && printf '0.19.1\n' > /out/VERSION

FROM ${CHAT2API_PYTHON_BASE_IMAGE}

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_CACHE_DIR=/root/.cache/pip

# Keep dependency installation in its own layer so application-source
# changes do not reinstall packages. Mirror endpoints are HTTPS and opt-in
# configurable via --build-arg; the last fallback is official PyPI.
# Pip still verifies TLS. Mirror packages are not cryptographically pinned
# until the project adds a fully hashed dependency lockfile.
ARG CHAT2API_PIP_PRIMARY_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
ARG CHAT2API_PIP_SECONDARY_INDEX=https://mirrors.aliyun.com/pypi/simple
COPY requirements.txt ./
RUN --mount=type=cache,id=chat2api-pip,target=/root/.cache/pip,sharing=locked \
    set -eu; \
    for index in "$CHAT2API_PIP_PRIMARY_INDEX" "$CHAT2API_PIP_SECONDARY_INDEX" https://pypi.org/simple; do \
      case "$index" in https://*/simple|https://*/simple/) ;; *) echo "Invalid HTTPS PyPI index" >&2; exit 1;; esac; \
      echo "chat2api pip: attempting HTTPS index $index (bounded to 900s)"; \
      if timeout --signal=TERM --kill-after=10s 900s \
        python -m pip install --index-url "$index" --timeout 25 --retries 2 -r requirements.txt; then \
        echo "chat2api pip: dependency installation succeeded"; \
        exit 0; \
      fi; \
      echo "chat2api pip: index unavailable or timed out; trying next source" >&2; \
    done; \
    echo "chat2api pip: all configured HTTPS indexes failed" >&2; \
    exit 1

COPY app ./app
COPY --from=katex-assets /out/ ./app/vendor/katex/
COPY scripts/bootstrap_linux_worker.sh ./scripts/bootstrap_linux_worker.sh

# Worker hosts no longer clone GitHub. Ship the exact worker payload in the
# center-server image and expose it as a verified tarball from /bootstrap/.
COPY chrome_extension ./worker_payload/chrome_extension
COPY scripts/native_page_diagnostic_v1.py scripts/native_page_tool_control.py ./worker_payload/scripts/
COPY scripts/native_page_diagnostic_v1.py ./scripts/native_page_diagnostic_v1.py
COPY scripts/linux_worker_resource_diagnostic.py ./scripts/linux_worker_resource_diagnostic.py
COPY scripts/linux_worker_agent.py scripts/linux_worker_agent_v43.py scripts/linux_worker_agent_v44.py scripts/linux_worker_device_controller.py scripts/linux_worker_resource_tool_control.py scripts/linux_worker_extension_pair.py scripts/linux_worker_proxy.py scripts/linux_worker_remote_login.py scripts/linux_worker_remote_clipboard_v45.py scripts/linux_worker_tab_init.py scripts/linux_worker_resource_probe.py scripts/linux_worker_slot_service_worker_recovery.py ./worker_payload/scripts/
COPY scripts/linux_worker_watchdog.sh scripts/linux_worker_generation_probe.sh scripts/linux_extension_autoreload.sh scripts/linux_extension_autoreload_v43.sh scripts/linux_worker_proxy_apply.sh scripts/linux_worker_initialize.sh scripts/linux_worker_upgrade.sh scripts/linux_worker_chrome_launcher.sh scripts/linux_worker_diagnostics.sh scripts/linux_worker_device_controller_helper.sh scripts/linux_worker_slot_chrome_launcher.sh ./worker_payload/scripts/
RUN chmod 755 /app/scripts/bootstrap_linux_worker.sh /app/worker_payload/scripts/linux_worker_generation_probe.sh /app/worker_payload/scripts/linux_worker_device_controller_helper.sh /app/worker_payload/scripts/linux_worker_slot_chrome_launcher.sh \
    && mkdir -p /app/data /app/bootstrap \
    && python - <<'PY'
import hashlib
import tarfile
from pathlib import Path

root = Path('/app/worker_payload')
out = Path('/app/bootstrap/linux-worker-bundle.tar.gz')
with tarfile.open(out, 'w:gz', compresslevel=6) as tar:
    for path in sorted(root.rglob('*')):
        if path.is_file():
            info = tar.gettarinfo(str(path), arcname=str(path.relative_to(root)))
            info.mtime = 0
            with path.open('rb') as handle:
                tar.addfile(info, handle)
digest = hashlib.sha256(out.read_bytes()).hexdigest()
Path('/app/bootstrap/linux-worker-bundle.sha256').write_text(digest + '\n', encoding='utf-8')
PY

# Stamp the exact repository commit for safe next-update baseline validation.
ARG CHAT2API_BUILD_COMMIT=unknown
ARG CHAT2API_RELEASE_VERSION=unknown
ENV CHAT2API_BUILD_COMMIT=${CHAT2API_BUILD_COMMIT}
LABEL org.opencontainers.image.revision="${CHAT2API_BUILD_COMMIT}" \
      org.opencontainers.image.version="${CHAT2API_RELEASE_VERSION}"

EXPOSE 8765
# exec makes uvicorn PID 1 inside the container so Docker SIGTERM reaches the
# server directly during an update instead of relying on /bin/sh forwarding it.
CMD ["sh", "-c", "exec uvicorn app.entry:app --host ${CHAT2API_HOST:-0.0.0.0} --port ${CHAT2API_PORT:-8765} --proxy-headers --forwarded-allow-ips=${CHAT2API_FORWARDED_ALLOW_IPS:-127.0.0.1,::1,172.19.0.1} --timeout-graceful-shutdown 35"]