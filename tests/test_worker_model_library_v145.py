from __future__ import annotations

from types import SimpleNamespace
from pathlib import Path

from app.worker_model_library_v145_patch import (
    VALIDATION_REVISION,
    _mark_pending,
    _free_default_composer_eligible,
    _configured_default_model,
    _free_default_route,
    _validated_model_rows,
    _selectable_observed_model_ids,
    _selectable_observed_model_rows,
)


def _registry(metadata: dict):
    client = SimpleNamespace(metadata=dict(metadata))
    return SimpleNamespace(clients={"ext_test": client})


def test_validated_rows_require_fresh_validation_state_and_revision():
    row = {
        "id": "gpt-6-astra",
        "label": "GPT-6 Astra",
        "validated": True,
        "validation_revision": VALIDATION_REVISION,
        "capabilities": ["text"],
    }
    pending = _registry({
        "model_validation_state": "pending",
        "model_validation_revision": VALIDATION_REVISION,
        "models": [row],
    })
    assert _validated_model_rows(pending, "ext_test") == []

    stale = _registry({
        "model_validation_state": "validated",
        "model_validation_revision": VALIDATION_REVISION - 1,
        "models": [row],
    })
    assert _validated_model_rows(stale, "ext_test") == []

    fresh = _registry({
        "model_validation_state": "validated",
        "model_validation_revision": VALIDATION_REVISION,
        "models": [row],
    })
    assert [item["id"] for item in _validated_model_rows(fresh, "ext_test")] == ["gpt-6-astra"]


def test_only_worker_validated_normal_models_survive_catalog_filter():
    registry = _registry({
        "model_validation_state": "validated",
        "model_validation_revision": VALIDATION_REVISION,
        "models": [
            {"id": "gpt-6-astra", "validated": True, "validation_revision": VALIDATION_REVISION},
            {"id": "gpt-5.6-sol", "validated": False, "validation_revision": VALIDATION_REVISION},
            {"id": "gpt-image", "validated": True, "validation_revision": VALIDATION_REVISION},
            {"id": "default", "validated": True, "validation_revision": VALIDATION_REVISION},
        ],
    })
    assert [item["id"] for item in _validated_model_rows(registry, "ext_test")] == ["gpt-6-astra"]


def test_connect_enable_bind_boundary_clears_old_model_authority():
    registry = _registry({
        "model_validation_state": "validated",
        "model_validation_revision": VALIDATION_REVISION,
        "current_model": "gpt-6-astra",
        "models": [
            {"id": "gpt-6-astra", "validated": True, "validation_revision": VALIDATION_REVISION},
        ],
    })
    _mark_pending(registry, "ext_test", "connect")
    metadata = registry.clients["ext_test"].metadata
    assert metadata["models"] == []
    assert metadata["current_model"] is None
    assert metadata["model_validation_state"] == "pending"
    assert metadata["model_validation_trigger"] == "connect"


def test_worker_scripts_have_no_static_normal_model_catalog_fallback():
    root = Path(__file__).resolve().parents[1] / "chrome_extension"
    routing = (root / "model_routing_v2.js").read_text(encoding="utf-8")
    contract = (root / "model_contract_v25.js").read_text(encoding="utf-8")
    account = (root / "background_account_v20.js").read_text(encoding="utf-8")
    background = (root / "background_model_library_v145.js").read_text(encoding="utf-8")

    assert "STATIC_MODELS" not in routing
    assert "rows.push({\n        id: MINI_MODEL" not in contract
    assert "base.models = [{ ...MINI_MODEL }]" not in account
    assert "modelValidationRuntimeNonce" in background
    assert "sendValidatedExtensionStatusV145" in background


def test_worker_model_catalog_auto_sync_is_read_only_and_admin_verification_remains_explicit():
    root = Path(__file__).resolve().parents[1] / "chrome_extension"
    background = (root / "background_model_library_v145.js").read_text(encoding="utf-8")
    content = (root / "content_model_library_v145.js").read_text(encoding="utf-8")
    assert "syncObservedChoices" in background
    assert "chatgpt-tab-ready" in background
    assert "chatgpt-tab-activated" in background
    assert "periodic-chatgpt-picker-refresh" in background
    assert "periodInMinutes: 5" in background
    assert "automatic: options.automatic === true" in background
    assert "automaticInspectionSafe" in content
    sync_body = background.split("async function syncObservedChoices", 1)[1].split("function scheduleObservedSync", 1)[0]
    assert "chat2api.model.select.v145" not in sync_body
    assert 'message?.type !== "model.task.v147"' in background
    assert "chat2api.models.validate.v145" in background
    assert "chat2api.model.select.v145" in content


def test_worker_model_auto_catalog_sync_browser_integration():
    import shutil
    import subprocess
    if shutil.which("node") is None:
        return
    path = Path(__file__).resolve().parents[1] / "tests" / "worker_model_auto_catalog_sync_v1.mjs"
    run = subprocess.run([shutil.which("node"), str(path)], capture_output=True, text=True, check=False, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr


def test_free_default_mini_route_requires_ready_composer_and_reliable_plan() -> None:
    def r(meta, ready=True):
        client = SimpleNamespace(metadata=meta, connection_enabled=True)
        return SimpleNamespace(clients={"ext_test": client}, chatgpt_routing_ready=lambda _: ready)

    details = {
        "account_type": "free",
        "account_detection_confidence": "high",
        "account_plan_confirmed": True,
        "account_model_control_present": False,
        "chatgpt_login_state": "ready",
        "chatgpt_login_composer_ready": True,
        "model_validation_state": "failed",
        "model_validation_revision": VALIDATION_REVISION,
        "models": [],
    }
    assert _free_default_composer_eligible(r(details), "ext_test")
    assert not _free_default_composer_eligible(r(details, False), "ext_test")
    assert not _free_default_composer_eligible(r({**details, "account_type": "paid"}), "ext_test")
    assert not _free_default_composer_eligible(r({**details, "account_detection_confidence": "low"}), "ext_test")
    assert not _free_default_composer_eligible(r({**details, "account_plan_confirmed": False}), "ext_test")
    assert not _free_default_composer_eligible(r({k:v for k,v in details.items() if k != "account_plan_confirmed"}), "ext_test")
    assert not _free_default_composer_eligible(r({**details, "account_model_control_present": True}), "ext_test")
    assert _validated_model_rows(r(details), "ext_test") == []

    configured = r(details)
    configured.legacy_minimum_model = lambda: "gpt-5.6-sol"
    assert _configured_default_model(configured) == "gpt-5.6-sol"
    assert _free_default_route(configured, "ext_test", "gpt-5.6-sol")
    assert not _free_default_route(configured, "ext_test", "gpt-5.5-mini")
    configured.legacy_minimum_model = lambda: "gpt-6"
    assert _free_default_route(configured, "ext_test", "gpt-6")
    configured.legacy_minimum_model = lambda: None
    assert not _free_default_route(configured, "ext_test", "gpt-6")


def test_browser_free_compatibility_does_not_fake_validated_model_evidence() -> None:
    root = Path(__file__).resolve().parents[1] / "chrome_extension"
    source = (root / "model_routing_v2.js").read_text(encoding="utf-8")
    assert 'FREE_DEFAULT_MINI' not in source
    assert 'serverFreeDefaultRoute' in source
    assert 'await freeDefaultComposerEligible(tab)' in source
    assert 'profile.plan_confirmed===true' in source
    assert 'profile.composer_ready===true' in source
    assert 'model_selection_validated: !defaultModelRequested && !freeDefaultCompat' in source
    assert 'effective_model: (defaultModelRequested || freeDefaultCompat) ? null : requestedModel' in source
    assert '"free-default-compatibility-unverified"' in source
    assert "await selectValidatedModel(tab.id, requestedModel)" in source


def test_free_default_mini_browser_integration() -> None:
    import shutil
    import subprocess
    if shutil.which("node") is None:
        return
    path = Path(__file__).resolve().parents[1] / "tests" / "free_mini_without_picker_v145.mjs"
    run = subprocess.run(["node", str(path)], capture_output=True, text=True, check=False, timeout=30)
    assert run.returncode == 0, run.stdout + run.stderr


def test_model_catalog_never_leaks_dynamic_model_eligibility_across_workers():
    from fastapi import FastAPI
    from app.worker_model_library_v145_patch import install_worker_model_library_v145_patch

    class Registry:
        def __init__(self):
            self.minimum = "gpt-5.6-sol"
            self.clients = {
                "ext_free": SimpleNamespace(connection_enabled=True, metadata={
                    "account_type": "free", "account_detection_confidence": "high",
                    "account_plan_confirmed": True,
                    "account_model_control_present": False, "models": [],
                }),
                "ext_paid": SimpleNamespace(connection_enabled=True, metadata={
                    "account_type": "plus", "model_validation_state": "validated",
                    "model_validation_revision": VALIDATION_REVISION,
                    "models": [{"id": "gpt-6", "validated": True,
                                "validation_revision": VALIDATION_REVISION}],
                }),
            }
        def online_client_ids(self):
            return list(self.clients)
        def chatgpt_routing_ready(self, client_id):
            return True
        def legacy_minimum_model(self):
            return self.minimum
        def client_models(self, client_id):
            return []
        def supports_model(self, client_id, model):
            return False
        def model_catalog(self, online_only=True):
            return []
        async def attach(self, *args, **kwargs):
            pass
        async def register(self, *args, **kwargs):
            return ("ext_free", "token")
        async def set_connection_enabled(self, *args, **kwargs):
            return None
        async def save(self):
            pass

    from app import model_capability_routing_patch as routing
    original_compatible = routing._compatible
    original_dynamic = routing._is_dynamic_text_model
    try:
        registry = Registry()
        app = FastAPI()
        app.state.registry = registry
        install_worker_model_library_v145_patch(app)
        rows = {row["id"]: row for row in registry.model_catalog()}
        assert rows["gpt-5.6-sol"]["clients"] == ["ext_free"]
        assert rows["gpt-5.6-sol"]["validated"] is False
        assert rows["gpt-6"]["clients"] == ["ext_paid"]
        assert registry.supports_model("ext_free", "gpt-5.6-sol")
        assert not registry.supports_model("ext_free", "gpt-6")
        from app.model_capability_routing_patch import _model_admission_evidence
        proof = _model_admission_evidence(registry, "ext_free", "gpt-5.6 sol")
        assert proof["configured_free_default_model"] == "gpt-5.6-sol"
        assert proof["requested_matches_free_default"] is True
        assert proof["catalog_supports_model"] is True
        assert proof["account_plan_confirmed"] is True
        assert routing._compatible(registry, "ext_free", "gpt-5.6-sol")
        previous_supports = registry.supports_model
        registry.supports_model = lambda client_id, model: False
        assert not routing._compatible(registry, "ext_free", "gpt-5.6-sol")
        registry.supports_model = previous_supports

        registry.minimum = "gpt-6"
        rows = {row["id"]: row for row in registry.model_catalog()}
        assert "gpt-5.6-sol" not in rows
        assert rows["gpt-6"]["clients"] == ["ext_free", "ext_paid"]
        assert rows["gpt-6"]["compatibility_clients"] == ["ext_free"]
        assert rows["gpt-6"]["validated"] is True
        assert registry.is_free_default_route("ext_free", "gpt-6")
        assert not registry.is_free_default_route("ext_paid", "gpt-6")



    finally:
        routing._compatible = original_compatible
        routing._is_dynamic_text_model = original_dynamic

def test_picker_observations_are_candidates_not_served_model_proof():
    registry = _registry({
        "model_validation_state": "discovered",
        "model_validation_revision": VALIDATION_REVISION,
        "models": [],
        "model_observed_choices": [
            {"id": "gpt-6", "selectable": True, "validated": False},
            {"id": "gpt-5.6-sol", "selectable": True, "validated": False},
            {"id": "gpt-5.5", "selectable": False, "validated": False},
        ],
    })
    assert _selectable_observed_model_ids(registry, "ext_test") == {"gpt-6", "gpt-5.6-sol"}
    assert _validated_model_rows(registry, "ext_test") == []
    _mark_pending(registry, "ext_test", "reconnect")
    assert _selectable_observed_model_ids(registry, "ext_test") == set()


def test_observed_chatgpt_picker_rows_are_fresh_selectable_and_not_validated():
    registry = _registry({
        "model_validation_state": "discovered",
        "model_validation_revision": VALIDATION_REVISION,
        "model_observed_choices": [
            {"id": "gpt-6", "label": "GPT-6", "selectable": True},
            {"id": "gpt-6-reasoning", "label": "GPT-6 Reasoning", "selectable": True},
            {"id": "gpt-retired", "label": "Retired", "selectable": False},
            {"id": "gpt-ignored", "label": "Ignored", "selectable": "true"},
        ],
    })
    rows = _selectable_observed_model_rows(registry, "ext_test")
    assert [row["id"] for row in rows] == ["gpt-6", "gpt-6-reasoning"]
    assert all(row["selectable"] is True and row["validated"] is False for row in rows)
    assert _selectable_observed_model_ids(registry, "ext_test") == {"gpt-6", "gpt-6-reasoning"}

    pending = _registry({
        "model_validation_state": "pending",
        "model_validation_revision": VALIDATION_REVISION,
        "model_observed_choices": [{"id": "gpt-6", "selectable": True}],
    })
    assert _selectable_observed_model_rows(pending, "ext_test") == []


def test_free_default_compatibility_catalog_entry_is_not_selectable_in_the_chat_picker():
    source = (Path(__file__).resolve().parents[1] / "app" / "worker_model_library_v145_patch.py").read_text(encoding="utf-8")
    block = source.split('"source": "free-default-compatibility-unverified"', 1)[1].split("})", 1)[0]
    assert '"selectable": False' in block


def test_model_identity_preserves_new_suffixes_and_dated_revisions():
    from app.model_catalog import normalize_concrete_model_id
    ids = (
        "gpt-6-sol", "gpt-6-sol-2027-01-01", "gpt-6-sol-new-tier",
        "gpt-6-astra:preview", "gpt-7-nova", "gpt-7-nova-2027",
    )
    assert [normalize_concrete_model_id(model) for model in ids] == list(ids)
    assert normalize_concrete_model_id("gpt-6-sol-wm") == "gpt-6-sol"
    assert normalize_concrete_model_id("default") is None
    registry = _registry({
        "model_validation_state": "validated",
        "model_validation_revision": VALIDATION_REVISION,
        "models": [
            {"id": model, "validated": True, "validation_revision": VALIDATION_REVISION}
            for model in ids
        ],
    })
    assert [row["id"] for row in _validated_model_rows(registry, "ext_test")] == list(ids)


def test_model_evidence_does_not_resurrect_removed_choices():
    from app.worker_model_library_v145_patch import _selectable_observed_model_rows
    metadata = {
        "model_validation_state": "discovered",
        "model_validation_revision": VALIDATION_REVISION,
        "model_observed_choices": [
            {"id": "gpt-7-nova", "selectable": True},
            {"id": "gpt-7-nova-2027", "selectable": True},
            {"id": "gpt-6-sol-new-tier", "selectable": False},
        ],
    }
    registry = _registry(metadata)
    assert [row["id"] for row in _selectable_observed_model_rows(registry, "ext_test")] == [
        "gpt-7-nova", "gpt-7-nova-2027",
    ]
    registry.clients["ext_test"].metadata["model_observed_choices"] = [
        {"id": "gpt-7-nova-2027", "selectable": True},
    ]
    assert [row["id"] for row in _selectable_observed_model_rows(registry, "ext_test")] == ["gpt-7-nova-2027"]
