from pathlib import Path

from app.models import ChatCompletionRequest, ChatMessage, TestRunCreate
from app.v21_4_model_contract_patch import (
    _normalize_payload_models,
    canonical_model_id,
)


ROOT = Path(__file__).resolve().parents[1]


def test_model_ids_replace_whitespace_with_hyphens():
    assert canonical_model_id("gpt-5.5 mini") == "gpt-5.5-mini"
    assert canonical_model_id(" GPT-5.6 Sol ") == "gpt-5.6-sol"
    assert canonical_model_id("gpt   live mini") == "gpt-live-mini"


def test_chat_completion_normalizes_model_id_before_routing_and_history():
    body = ChatCompletionRequest(
        model="GPT-5.5 Mini",
        messages=[ChatMessage(role="user", content="hello")],
    )
    assert body.model == "gpt-5.5-mini"


def test_test_run_model_ids_are_canonical_too():
    report = TestRunCreate(run_id="case-1", test_type="chat", status="passed", model="gpt-5.5 mini")
    assert report.model == "gpt-5.5-mini"


def test_normalization_never_invents_model_capabilities():
    for model in ("gpt-5.5 mini", "GPT-7 Future", "gpt-99-new-tier"):
        row = _normalize_payload_models({"id": model, "capabilities": ["text"]})
        assert row == {"id": canonical_model_id(model), "capabilities": ["text"]}
        assert "capabilities" not in _normalize_payload_models({"model": model})


def test_extension_loads_model_contract_after_affinity():
    entry = (ROOT / "chrome_extension" / "background_entry.js").read_text(encoding="utf-8")
    assert '"model_affinity_v23.js"' in entry
    assert '"model_contract_v25.js"' in entry
    assert entry.index('"model_affinity_v23.js"') < entry.index('"model_contract_v25.js"')


def test_extension_normalization_preserves_dynamic_capability_evidence():
    import subprocess
    source = r"""
const fs = require("node:fs"), vm = require("node:vm"), assert = require("node:assert/strict");
const context = {handleServerMessage: async x => x};
vm.createContext(context);
vm.runInContext(fs.readFileSync("chrome_extension/model_contract_v25.js","utf8"),context);
const input = [
  {id:"GPT-5.5 Mini",capabilities:["text"]},
  {id:"GPT-7 Future",capabilities:["text","vision"]},
  {id:"GPT-99 new-tier"},
];
const rows=context.chat2apiNormalizeModelsV25(input);
assert.equal(JSON.stringify(rows),JSON.stringify([
  {id:"gpt-5.5-mini",capabilities:["text"]},
  {id:"gpt-7-future",capabilities:["text","vision"]},
  {id:"gpt-99-new-tier"},
]));
assert.equal(input[0].id,"GPT-5.5 Mini");
"""
    run = subprocess.run(["node", "-e", source], cwd=ROOT, capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
