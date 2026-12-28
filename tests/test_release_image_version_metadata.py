from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_release_image_version_metadata_is_derived_from_runtime_contract():
    dockerfile = (ROOT / "Dockerfile").read_text("utf-8")
    compose = (ROOT / "docker-compose.yml").read_text("utf-8")
    updater = (ROOT / "scripts" / "chat2api_server_update.sh").read_text("utf-8")
    release = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    smoke = (ROOT / ".github" / "workflows" / "production-image-smoke.yml").read_text("utf-8")

    assert "ARG CHAT2API_RELEASE_VERSION=unknown" in dockerfile
    assert "ARG CHAT2API_RELEASE_VERSION=0.22.293" not in dockerfile
    assert "CHAT2API_RELEASE_VERSION: ${CHAT2API_RELEASE_VERSION:-unknown}" in compose
    assert "SERVER_RUNTIME_VERSION" in updater
    assert "CHAT2API_RELEASE_VERSION=$release_version" in updater
    assert "CHAT2API_RELEASE_VERSION=${{ steps.version.outputs.server }}" in release
    assert 'CHAT2API_RELEASE_VERSION="$server_version"' in smoke
    assert "org.opencontainers.image.version" in smoke
    assert 'test "$image_version" = "$server_version"' in smoke
    subprocess.run(["bash", "-n", str(ROOT / "scripts" / "chat2api_server_update.sh")], check=True)
