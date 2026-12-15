from pathlib import Path

from app.runtime_contract import RELEASE_VERSION as CURRENT_RELEASE_VERSION

ROOT = Path(__file__).resolve().parents[1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_worker_disable_is_blocked_while_broker_owns_active_requests() -> None:
    server = read("app/worker_disable_authority_patch.py")
    extension = read("chrome_extension/background_worker_master_switch_v61.js")
    assert "def active_request_ids(client_id: str)" in server
    assert "require_disable_lease(client_id)" in server
    assert "worker_active_request_lease" in server
    assert "activeRequestLease()" in extension
    assert "active_request_disable_lease_revision: 79" in extension
    assert "Worker has active requests; disable is blocked" in extension


def test_composer_clear_is_not_submission_confirmation() -> None:
    request = read("chrome_extension/content_request_v6.js")
    assert 'reason: "composer-cleared"' not in request
    assert "submission_liveness_revision: 80" in request
    settle = request.split("async function settleAfterPromptLeftComposer(", 1)[1].split(
        "async function rewriteDriftedDraft(", 1
    )[0]
    # Preserve the attachment/short-text budgets and allow long native editor
    # transactions the same passive settlement budget, bounded by the deadline.
    assert "active.attachmentCount > 0 || active.prompt?.length >= 8192 ? 45000 : 20000" in settle
    assert "if (!active.cancelled && remaining > 0)" in settle
    assert 'waitAfterSend(active, "late", Math.min(lateBudget, remaining))' in settle
    assert "if (confirmed) return confirmed;" in settle
    assert "this request's accepted user turn or response evidence" in settle
    assert 'duplicate send was suppressed");' in settle


def test_multimodal_waits_for_upload_processing_to_settle() -> None:
    multimodal = read("chrome_extension/content_multimodal_v78.js")
    assert "waitForUploadSettled" in multimodal
    assert "upload_settle_revision: 79" in multimodal
    assert "upload/processing did not settle before timeout" in multimodal
    assert "await delay(550)" not in multimodal


def test_v02275_release_contract_keeps_v79_lifecycle_guards() -> None:
    runtime = read("app/runtime_contract.py")
    manifest = read("chrome_extension/manifest.json")
    assert f'SERVER_RUNTIME_VERSION = "{CURRENT_RELEASE_VERSION}"' in runtime
    assert f'CHROME_BRIDGE_VERSION = "{CURRENT_RELEASE_VERSION}"' in runtime
    assert f'CHROME_BRIDGE_BUNDLE_VERSION = "{CURRENT_RELEASE_VERSION}"' in runtime
    assert f'"version": "{CURRENT_RELEASE_VERSION}"' in manifest
    assert '"active_request_disable_lease_v79": True' in runtime
    assert '"multimodal_upload_settle_v79": True' in runtime
    assert '"submission_liveness_v79": True' in runtime
