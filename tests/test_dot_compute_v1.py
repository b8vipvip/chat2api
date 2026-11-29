import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.dot_agent_v1 import parse_plan, planner_messages
from app.dot_compute_v1 import compute_binding

spec = importlib.util.spec_from_file_location("runner",Path(__file__).resolve().parents[1]/"scripts/dot_compute_runner.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_sandbox_fixed_boundary():
    cmd = runner.sandbox_command("dot-"+"a"*32,"example/image@sha256:"+"b"*64)
    for flag in ("--runtime=runsc","--network=none","--read-only","--cap-drop=ALL",
                 "--user=65532:65532","--memory=512m","--pids-limit=128","--pull=never"):
        assert flag in cmd
    assert "-v" not in cmd and "--privileged" not in cmd
    with pytest.raises(runner.Rejected):
        runner.sandbox_command("dot-"+"a"*32,"python:latest")


@pytest.mark.parametrize("url",["http://example.com","https://localhost","https://example.com@evil.test",
                               "https://example.com:444","https://example.com/#fragment"])
def test_browser_rejects_unapproved_urls(url):
    with pytest.raises(runner.Rejected):
        runner.approved_url(url,{"example.com"})


def test_browser_rejects_private_dns(monkeypatch):
    monkeypatch.setattr(runner.socket,"getaddrinfo",lambda *a,**kw:[(2,1,6,"",("127.0.0.1",443))])
    with pytest.raises(runner.Rejected):
        runner.public_addresses("example.com")


def test_compute_disabled_without_socket(monkeypatch):
    monkeypatch.delenv("CHAT2API_DOT_COMPUTE_SOCKET",raising=False)
    assert compute_binding("code") is None


def test_compute_tool_allowlist():
    task={"provider":"code","steps":"[]","goal":"calculate","instructions":""}
    assert parse_plan('{"action":"tool","name":"code.run_python","arguments":{"code":"print(2+2)"}}',task)["name"]=="code.run_python"
    with pytest.raises(ValueError):
        parse_plan('{"action":"tool","name":"browser.open_url","arguments":{"url":"https://example.com"}}',task)
    assert "browser.open_url" not in planner_messages(task)[0]["content"].split("Available tools and argument names: ")[-1]
