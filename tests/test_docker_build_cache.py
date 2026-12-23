from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_dockerfile_keeps_dependency_layer_cacheable():
    source = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert not source.startswith("# syntax=docker/dockerfile:")
    assert "ARG CHAT2API_NODE_BASE_IMAGE=public.ecr.aws/docker/library/node:22-alpine" in source
    assert "ARG CHAT2API_PYTHON_BASE_IMAGE=public.ecr.aws/docker/library/python:3.12-slim" in source
    assert "COPY requirements.txt ./" in source
    assert "COPY app ./app" in source
    assert source.index("COPY requirements.txt ./") < source.index("COPY app ./app")
    assert "--mount=type=cache,id=chat2api-pip,target=/root/.cache/pip,sharing=locked" in source
    assert 'python -m pip install --index-url "$index" --timeout 25 --retries 2 -r requirements.txt' in source
    assert "https://pypi.tuna.tsinghua.edu.cn/simple" in source
    assert "https://mirrors.aliyun.com/pypi/simple" in source
    assert "https://pypi.org/simple" in source
    assert "timeout --signal=TERM --kill-after=10s 900s" in source
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "CHAT2API_PIP_PRIMARY_INDEX:" in compose
    assert "CHAT2API_PIP_SECONDARY_INDEX:" in compose
    assert "--no-cache-dir" not in source
    assert "--prefer-binary" not in source


def test_dockerignore_excludes_churn_but_allows_worker_bundle_payload():
    entries = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    for required in {".git", ".github", ".env", "data", "docs", "tests"}:
        assert required in entries

    assert "scripts/*" in entries
    for allowed in {
        "!scripts/bootstrap_linux_worker.sh",
        "!scripts/linux_worker_agent.py",
        "!scripts/linux_worker_proxy.py",
        "!scripts/linux_worker_remote_login.py",
        "!scripts/linux_worker_watchdog.sh",
        "!scripts/linux_extension_autoreload.sh",
        "!scripts/linux_worker_proxy_apply.sh",
    }:
        assert allowed in entries

    assert "chrome_extension/**" in entries
    assert "!chrome_extension/" in entries
    assert "!chrome_extension/**" in entries



def test_video_renderer_base_image_is_overridable_without_changing_default():
    source = (ROOT / "Dockerfile.video-renderer").read_text(encoding="utf-8")
    assert source.startswith("ARG VIDEO_RENDERER_BASE_IMAGE=public.ecr.aws/docker/library/ubuntu:24.04\nFROM ${VIDEO_RENDERER_BASE_IMAGE}\n")
    assert "apt-get install -y --no-install-recommends" in source
