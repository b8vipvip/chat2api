"""Runtime version evidence must use the exact bounded regular stamp."""
from __future__ import annotations

import os

import pytest

from app import runtime_code_identity as identity


@pytest.fixture
def stamp(tmp_path, monkeypatch):
    path = tmp_path / ".gptauto-runtime-sha"
    monkeypatch.setattr(identity, "_RUNTIME_STAMP", path)
    monkeypatch.setenv("CHAT2API_BUILD_COMMIT", "a" * 40)
    return path


def test_absence_uses_baked_version_and_valid_regular_stamp_overrides_it(stamp):
    assert identity.runtime_code_sha() == "a" * 40
    stamp.write_text("b" * 40 + "\n", encoding="ascii")
    assert identity.runtime_code_sha() == "b" * 40


@pytest.mark.parametrize("content", [b"", b"invalid", b"\xff", b"b" * 40 + b" " * 129])
def test_invalid_or_excessive_stamp_never_falls_back(stamp, content):
    stamp.write_bytes(content)
    assert identity.runtime_code_sha() == ""


def test_symlink_stamp_cannot_supply_unrelated_valid_sha(stamp):
    foreign = stamp.parent / "unrelated"
    foreign.write_text("c" * 40, encoding="ascii")
    try:
        stamp.symlink_to(foreign)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable on this test host")
    assert identity.runtime_code_sha() == ""
    foreign.unlink()
    assert identity.runtime_code_sha() == ""


def test_hardlinked_stamp_is_not_independent_runtime_evidence(stamp):
    foreign = stamp.parent / "unrelated"
    foreign.write_text("c" * 40, encoding="ascii")
    try:
        os.link(foreign, stamp)
    except (OSError, NotImplementedError):
        pytest.skip("hard links are unavailable on this test host")
    assert identity.runtime_code_sha() == ""


def test_replaced_stamp_during_open_never_reports_new_identity(stamp, monkeypatch):
    stamp.write_text("b" * 40, encoding="ascii")
    foreign = stamp.parent / "replacement"
    foreign.write_text("c" * 40, encoding="ascii")
    original = os.open

    def replaced(path, flags, *args, **kwargs):
        os.replace(foreign, stamp)
        return original(path, flags, *args, **kwargs)

    monkeypatch.setattr(identity.os, "open", replaced)
    assert identity.runtime_code_sha() == ""
