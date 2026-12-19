from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_reasoning_driver_mismatch_is_terminal_not_success():
    if not shutil.which("node"):
        return
    run = subprocess.run(
        ["node", str(ROOT / "tests" / "reasoning_verification_authority_v165.mjs")],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert run.returncode == 0, run.stdout + "\\n" + run.stderr


def test_server_default_routing_does_not_apply_or_verify_reasoning_ui_state():
    source = (ROOT / "chrome_extension" / "model_routing_v2.js").read_text(encoding="utf-8")
    handler = source[source.index("handleServerMessage = async function handleDynamicModelRouting"):]
    assert "prepareReasoning" not in handler
    assert "reasoning_default_unverified: true" in handler
    assert "logical_requested_reasoning: null" in handler
    assert "delete dispatchOptions.reasoning_level" in handler
    assert "delete dispatchOptions.reasoning_effort" in handler
