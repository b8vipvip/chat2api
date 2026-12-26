from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UpdaterImageRollbackTests(unittest.TestCase):
    def test_snapshot_happens_before_production_container_stop(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        replace = script.split("replace_chat2api_container() {", 1)[1].split("\nrollback() {", 1)[0]
        self.assertLess(replace.index("snapshot_previous_images"), replace.index("docker stop"))
        self.assertIn("docker inspect --format '{{.Image}}'", script)
        self.assertIn("docker inspect --format '{{.Config.Image}}'", script)

    def test_rollback_uses_retained_image_ids_without_registry_or_build(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        rollback = script.split("\nrollback() {", 1)[1].split("\nrestore_local_compose_backup() {", 1)[0]
        self.assertIn("restore_previous_image_tags", rollback)
        self.assertIn("replace_chat2api_container \"rollback\"", rollback)
        self.assertNotIn("docker compose build", rollback)
        self.assertNotIn("docker compose pull", rollback)
        restore = script.split("\nrestore_previous_image_tags() {", 1)[1].split("\nwait_renderer_healthy()", 1)[0]
        self.assertIn('api_backup_ref="chat2api-rollback-api:previous"', restore)
        self.assertIn('renderer_backup_ref="chat2api-rollback-renderer:previous"', restore)
        self.assertIn('docker image inspect "$api_backup_ref"', restore)
        self.assertIn('docker tag "$api_backup_ref" "$PREVIOUS_API_IMAGE_REF"', restore)
        self.assertIn('docker tag "$renderer_backup_ref" "$PREVIOUS_RENDERER_IMAGE_REF"', restore)
        self.assertIn('if [[ "$retained_id" != "$PREVIOUS_API_ROLLBACK_IMAGE_ID" ]]; then', restore)
        self.assertIn('[[ "$PREVIOUS_API_ROLLBACK_IMAGE_ID" == sha256:*', restore)
        self.assertIn('if [[ "$retained_id" != "$PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID" ]]; then', restore)
        self.assertNotIn('docker tag "$PREVIOUS_API_IMAGE_ID" "$PREVIOUS_API_IMAGE_REF"', restore)
        self.assertNotIn("docker compose build", restore)
        self.assertNotIn("docker compose pull", restore)

    def test_container_discovery_requires_success_and_includes_stopped_services(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        start = script.index("service_container_ids() {")
        end = script.index("\nensure_previous_image_available()", start)
        discovery = script[start:end]
        self.assertIn("docker ps -aq --no-trunc", discovery)
        self.assertNotIn("|| true", discovery)

    @staticmethod
    def _run_updater_functions(shell_fixture, operation):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        discovery = script[script.index("service_container_ids() {"):script.index("\nensure_previous_image_available() {")]
        snapshot = script[script.index("snapshot_previous_images() {"):script.index("\nrestore_previous_image_tags() {")]
        replace = script[script.index("replace_chat2api_container() {"):script.index("\nrollback() {")]
        # Invoke the real functions in the same conditional context as the
        # updater main flow. A fake Docker command prevents any host mutation.
        fixture = r"""
set -Eeuo pipefail
APP_DIR=.
COMPOSE_SERVICE=chat2api
PREVIOUS_IMAGES_SNAPSHOTTED=false
DEPLOYMENT_STARTED=false
PREVIOUS_API_CONTAINER_ID=""
PREVIOUS_RENDERER_CONTAINER_ID=""
PREVIOUS_API_IMAGE_ID=""
PREVIOUS_RENDERER_IMAGE_ID=""
CONTAINER_STOP_COMMAND_SECONDS=15
CONTAINER_STOP_SECONDS=10
CONTAINER_REMOVE_COMMAND_SECONDS=15
COMPOSE_UP_COMMAND_SECONDS=15
printf -v API '%064d' 1
printf -v RENDERER '%064d' 2
printf -v ANOTHER '%064d' 3
log() { printf '%s\n' "$*" >&2; }
timeout() {
  while [[ "$1" == --* ]]; do shift; done
  shift
  [[ "$1" == docker ]] || return 88
  "$@"
}
ensure_previous_image_available() {
  printf 'sha256:backup'
}
"""
        return subprocess.run(
            ["bash", "-c", fixture + discovery + snapshot + replace + shell_fixture + operation],
            text=True, capture_output=True, check=True, timeout=10,
        )

    def test_docker_discovery_failure_is_not_a_fresh_install(self):
        fixture = r"""
docker() {
  if [[ "$1" == ps ]]; then return 124; fi
  echo "unexpected docker mutation: $*" >&2
  return 88
}
"""
        result = self._run_updater_functions(fixture, r"""
if snapshot_previous_images; then exit 10; fi
[[ "$PREVIOUS_IMAGES_SNAPSHOTTED" == false ]]
[[ "$DEPLOYMENT_STARTED" == false ]]
""")
        self.assertIn("refusing to assume a fresh installation", result.stderr)
        self.assertNotIn("unexpected docker mutation", result.stderr)

    def test_snapshot_rejects_ambiguous_api_and_renderer_without_api(self):
        fixture = r"""
docker() {
  if [[ "$1" == ps ]]; then
    if [[ "$*" == *service=chat2api* ]]; then
      if [[ "${API_PRESENT:-true}" == true ]]; then printf '%s\n%s\n' "$API" "$ANOTHER"; fi
    else printf '%s\n' "$RENDERER"; fi
    return 0
  fi
  echo "unexpected docker mutation: $*" >&2
  return 88
}
"""
        result = self._run_updater_functions(fixture, r"""
if snapshot_previous_images; then exit 10; fi
[[ "$PREVIOUS_IMAGES_SNAPSHOTTED" == false ]]
""")
        self.assertIn("identity is ambiguous", result.stderr)
        self.assertNotIn("unexpected docker mutation", result.stderr)
        fixture += "\nAPI_PRESENT=false\n"
        result = self._run_updater_functions(fixture, r"""
if snapshot_previous_images; then exit 10; fi
[[ "$PREVIOUS_IMAGES_SNAPSHOTTED" == false ]]
""")
        self.assertIn("renderer exists without previous API", result.stderr)

    def test_changed_container_generation_or_config_failure_aborts_before_stop(self):
        fixture = r"""
docker() {
  case "$1" in
    ps)
      if [[ "$*" == *service=chat2api* ]]; then printf '%s\n' "$API"
      else printf '%s\n' "$RENDERER"; fi
      ;;
    inspect)
      if [[ "$3" == '{{.Image}}' ]]; then printf 'sha256:old\n'
      else printf 'local:old\n'; fi
      ;;
    compose)
      if [[ "$2" == config && "$3" == --services ]]; then
        if [[ "${CONFIG_FAIL:-false}" == true ]]; then return 55; fi
        printf 'chat2api\nvideo-renderer\n'
      else echo "unexpected docker mutation: $*" >&2; return 88; fi
      ;;
    *) echo "unexpected docker mutation: $*" >&2; return 88 ;;
  esac
}
"""
        for change, diagnostic in (
            ('API="$ANOTHER"', "containers changed after rollback snapshot"),
            ('RENDERER="$ANOTHER"', "containers changed after rollback snapshot"),
            ('CONFIG_FAIL=true', ""),
        ):
            with self.subTest(change=change):
                result = self._run_updater_functions(fixture, r"""
snapshot_previous_images
""" + change + r"""
if replace_chat2api_container deploy; then exit 10; fi
[[ "$DEPLOYMENT_STARTED" == false ]]
""")
                if diagnostic:
                    self.assertIn(diagnostic, result.stderr)
                self.assertNotIn("unexpected docker mutation", result.stderr)

    def test_successful_empty_discovery_is_a_fresh_install(self):
        fixture = r"""
docker() {
  if [[ "$1" == ps ]]; then return 0; fi
  echo "unexpected docker mutation: $*" >&2
  return 88
}
"""
        result = self._run_updater_functions(fixture, r"""
snapshot_previous_images
[[ "$PREVIOUS_IMAGES_SNAPSHOTTED" == true ]]
[[ "$DEPLOYMENT_STARTED" == false ]]
""")
        self.assertIn("fresh installation", result.stderr)
        self.assertNotIn("unexpected docker mutation", result.stderr)

    def test_runtime_identity_can_fall_back_to_preserved_oci_revision_label(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        start = script.index("runtime_sha_for_container() {")
        end = script.index("\nverify_running_revision()", start)
        identity = script[start:end]
        self.assertIn('org.opencontainers.image.revision', identity)
        self.assertIn('docker inspect', identity)
        self.assertIn('[[ "$sha" =~ ^[a-f0-9]{40}$ ]]', identity)


    def test_image_snapshot_command_substitution_does_not_capture_log_lines(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        start = script.index("ensure_previous_image_available() {")
        end = script.index("\nsnapshot_previous_images()", start)
        helper = script[start:end]
        self.assertIn('log "pinning previous $service image;', helper)
        for line in helper.splitlines():
            if line.lstrip().startswith("log "):
                self.assertTrue(line.rstrip().endswith(">&2"), line)

    def test_missing_previous_image_is_reconstructed_from_old_container_before_snapshot(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        snapshot = script.split("snapshot_previous_images() {", 1)[1].split("\nrestore_previous_image_tags()", 1)[0]
        recovery = script.split("ensure_previous_image_available() {", 1)[1].split("\nsnapshot_previous_images()", 1)[0]
        self.assertIn('PREVIOUS_RUNTIME_VERSION="$(python3', script)
        self.assertIn('git -C "$APP_DIR" rev-parse HEAD', script)
        self.assertIn('service_container_ids video-renderer', snapshot)
        self.assertIn('ensure_previous_image_available "$PREVIOUS_API_IMAGE_ID" chat2api "$api_id" chat2api-rollback-api:previous', snapshot)
        self.assertIn('ensure_previous_image_available "$PREVIOUS_RENDERER_IMAGE_ID" video-renderer "$renderer_id" chat2api-rollback-renderer:previous', snapshot)
        self.assertIn('chat2api_previous_image.py', recovery)
        self.assertIn('--release-version "$PREVIOUS_RUNTIME_VERSION"', recovery)
        self.assertIn('--from-commit "$FROM_COMMIT"', recovery)
        self.assertIn('["git", "-C", str(repo_dir), "show", f"{from_commit}:{dockerfile}"]', (ROOT / "scripts/chat2api_previous_image.py").read_text())
        self.assertIn('["docker", "export", "--output", tar_path, container_id]', (ROOT / "scripts/chat2api_previous_image.py").read_text())
        self.assertIn('["docker", "import"]', (ROOT / "scripts/chat2api_previous_image.py").read_text())
        self.assertIn('--container-id "$container_id"', recovery)
        self.assertIn('--backup-ref "$backup_ref"', recovery)
        self.assertIn('--repo-dir "$APP_DIR"', recovery)
        self.assertIn('--data-dir "$DATA_DIR"', recovery)
        self.assertIn('--export-timeout 180', recovery)
        self.assertIn('PREVIOUS_API_ROLLBACK_IMAGE_ID', snapshot)
        self.assertIn('PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID', snapshot)

    def test_missing_image_recovery_is_documented_as_offline_rootfs_export(self):
        docs = (ROOT / "docs" / "SERVER_WEB_UPDATE.md").read_text()
        self.assertIn("Dockerfile.video-renderer", docs)
        self.assertIn("导出仍在运行的容器 rootfs", docs)
        self.assertIn("导出不包含挂载卷", docs)
        self.assertIn("不再依赖 Docker Hub 或 GHCR", docs)
        self.assertIn("不构建、不停止或替换生产容器", docs)

    def test_snapshot_is_only_taken_for_forward_deployment(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        self.assertIn('if [[ "$phase" == "deploy" ]]; then', script)
        self.assertIn('PREVIOUS_API_IMAGE_ID=""', script)
        self.assertIn('PREVIOUS_RENDERER_IMAGE_ID=""', script)
        self.assertIn('PREVIOUS_API_ROLLBACK_IMAGE_ID=""', script)
        self.assertIn('PREVIOUS_RENDERER_ROLLBACK_IMAGE_ID=""', script)

    def test_deployment_mutation_flag_is_set_only_after_image_snapshot(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        replace = script.split("replace_chat2api_container() {", 1)[1].split("\nrollback() {", 1)[0]
        self.assertLess(replace.index("snapshot_previous_images || return 1"), replace.index('DEPLOYMENT_STARTED="true"'))
        self.assertLess(replace.index('DEPLOYMENT_STARTED="true"'), replace.index('docker stop --timeout'))
        self.assertNotIn('DEPLOYMENT_STARTED="true"\nif ! replace_chat2api_container', script)

    def test_renderer_healthcheck_is_required_before_deployment_is_accepted(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        self.assertIn("wait_renderer_healthy \"$renderer_id\" 240", script)
        self.assertIn("{{.State.Health.Status}}", script)
        self.assertIn("video-renderer Docker healthcheck passed", script)

    def test_release_publishes_both_images_only_after_exact_sha_gate(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertIn("packages: write", workflow)
        self.assertIn("steps.gate.outputs.ready == 'true'", workflow)
        self.assertIn("ghcr.io/${{ github.repository }}:sha-${{ steps.candidate.outputs.sha }}", workflow)
        self.assertIn("ghcr.io/${{ github.repository }}-video-renderer:sha-${{ steps.candidate.outputs.sha }}", workflow)
        self.assertIn("cache-to: type=gha,mode=max,scope=chat2api-production", workflow)
        self.assertIn("cache-to: type=gha,mode=max,scope=chat2api-video-renderer", workflow)
        self.assertIn("provenance: true", workflow)
        self.assertIn("sbom: true", workflow)
        self.assertIn('gh release create "$TAG" "$RUNNER_TEMP/chat2api-image-manifest/images.json"', workflow)
        self.assertIn("--draft", workflow)
        self.assertNotIn("--clobber", workflow)
        self.assertIn('"source_commit": "${SOURCE_SHA}"', workflow)
        self.assertIn('"digest": "${API_DIGEST}"', workflow)
        self.assertIn('"digest": "${RENDERER_DIGEST}"', workflow)

    def test_rollback_image_ids_are_pinned_before_build_can_replace_compose_tags(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        deployment = script.split('write_status "running" "strategy"', 1)[1]
        self.assertLess(deployment.index("snapshot_previous_images"), deployment.index("build_new_image"))
        replace = script.split("replace_chat2api_container() {", 1)[1].split("\\nrollback() {", 1)[0]
        self.assertIn('PREVIOUS_IMAGES_SNAPSHOTTED="true"', script)
        self.assertIn('if [[ "$PREVIOUS_IMAGES_SNAPSHOTTED" != "true" ]]; then', replace)

    def test_snapshot_failure_aborts_before_build_and_container_mutation(self):
        script = (ROOT / "scripts/chat2api_server_update.sh").read_text()
        deployment = script.split('write_status "running" "strategy"', 1)[1]
        snapshot = deployment.index("if ! snapshot_previous_images; then")
        build = deployment.index("build_new_image")
        self.assertLess(snapshot, build)
        self.assertIn('FAILED_CHECK="previous_image_snapshot"', deployment)
        self.assertLess(deployment.index('exit 8'), build)


if __name__ == "__main__":
    unittest.main()
