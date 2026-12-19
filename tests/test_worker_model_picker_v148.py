from pathlib import Path
import shutil
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_admin_chatgpt_picker_selection_v148_vm():
    if not shutil.which("node"):
        pytest.skip("Node.js is unavailable")
    result = subprocess.run(
        ["node", str(ROOT / "tests" / "model_picker_selection_v148.mjs")],
        cwd=ROOT, capture_output=True, text=True, timeout=35, check=False,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr


def test_model_source_ids_use_ext_transport_identity_without_rewriting_linux_management_key():
    unified = (ROOT / "app" / "admin_unified_workers_v153.js").read_text("utf-8")
    models = (ROOT / "app" / "admin_text_model_tasks_v147.js").read_text("utf-8")
    assert 'esc(text(worker?.extension_client_id)||"—（扩展未绑定）")' in unified
    assert 'data-unified-worker-id=' in unified
    assert 'row.dataset.linuxWorkerId' in unified
    assert '<code>${esc(id)}</code>' in models
    assert 'const workerById=new Map(workers.map(w=>[w.client_id,w]));' in models


def test_unclickable_observed_model_cannot_be_offered_for_routing():
    source = (ROOT / "app" / "worker_model_tasks_v147_patch.py").read_text("utf-8")
    browser = (ROOT / "chrome_extension" / "model_routing_v2.js").read_text("utf-8")
    assert 'if item["selectable"]' in source
    assert 'if model in disabled or not row["selectable"]' in source
    assert 'raw.selectable === false' in browser
    assert 'model_selection_validated: false' in browser
    assert 'model_selection_proof_stage: "server-default-no-picker"' in browser
    assert 'effective_model: null' in browser


def test_navigation_aware_model_selection_remains_admin_only():
    import subprocess
    if not shutil.which("node"):
        pytest.skip("Node.js is unavailable")
    result = subprocess.run(
        ["node", str(ROOT / "tests" / "model_switch_navigation_v149.mjs")],
        cwd=ROOT, capture_output=True, text=True, timeout=35, check=False,
    )
    assert result.returncode == 0, result.stdout + "\n" + result.stderr

    entry = (ROOT / "chrome_extension" / "background_entry.js").read_text("utf-8")
    background = (ROOT / "chrome_extension" / "background_model_library_v145.js").read_text("utf-8")
    routing = (ROOT / "chrome_extension" / "model_routing_v2.js").read_text("utf-8")
    content = (ROOT / "chrome_extension" / "content_model_library_v145.js").read_text("utf-8")
    assert '"background_model_switch_v149.js"' in entry
    assert "__CHAT2API_MODEL_SWITCH_V149__" in background
    assert "__CHAT2API_MODEL_SWITCH_V149__" not in routing
    assert 'model_selection_strategy: "server-default-no-ui"' in routing
    assert "selectValidatedModel" not in routing
    assert "model_authority" in routing
    assert '"chat2api.model.prepare.v149"' in content
    assert '"chat2api.model.commit.v149"' in content
    assert '"chat2api.model.inspect.v149"' in content
    assert "sendResponse({ ok: true, model: pending.model, click_acknowledged: true });" in content
    assert "queueMicrotask(() => {" in content
    assert 'const response = await authority.safeSelect(tab.id, requested);' in background
