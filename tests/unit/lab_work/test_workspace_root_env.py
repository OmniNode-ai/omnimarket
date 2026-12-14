# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26121: a ``onex lab-work`` item run by the Done gate finds the workspace root.

``onex lab-work run`` cannot read the lab bus lane declaration without a workspace root and
refuses with "no workspace root is set". The verifier hands such an item the directory it runs
in through ``OMNIBASE_PATH`` (the variable the CLI's ``--omnibase-path`` option reads), as it
already hands it the bus lane (OMN-26725).
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

ROOT_ENV = "OMNIBASE_PATH"
LAB_WORK_CHECK = {
    "check_type": "command",
    "check_value": "onex lab-work run --repo OmniNode-ai/omnimarket --kind test -- true",
}


@pytest.fixture(autouse=True)
def _no_inherited_contract_repo_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Done gate exports CONTRACT_REPO_DIR to this test; the verifier under test would
    then run its item in that directory instead of the one the test changes into."""
    monkeypatch.delenv("CONTRACT_REPO_DIR", raising=False)


def _fake_onex(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "onex"
    script.write_text(
        '#!/bin/sh\ntest "$OMNIBASE_PATH" = "$EXPECTED_ROOT"\n', encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return bin_dir


def test_verifier_exports_its_working_directory_as_the_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    bin_dir = _fake_onex(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("EXPECTED_ROOT", str(work.resolve()))
    monkeypatch.delenv(ROOT_ENV, raising=False)
    monkeypatch.chdir(work)
    ok, message = EvidenceCollector()._run_command_check(LAB_WORK_CHECK, "OMN-26121")
    assert ok, message


def test_verifier_keeps_a_root_the_caller_already_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = tmp_path / "work"
    work.mkdir()
    bin_dir = _fake_onex(tmp_path)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("EXPECTED_ROOT", "/the/callers/root")
    monkeypatch.setenv(ROOT_ENV, "/the/callers/root")
    monkeypatch.chdir(work)
    ok, message = EvidenceCollector()._run_command_check(LAB_WORK_CHECK, "OMN-26121")
    assert ok, message


def test_verifier_leaves_other_commands_without_a_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ROOT_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    check = {"check_type": "command", "check_value": 'test -z "$OMNIBASE_PATH"'}
    ok, message = EvidenceCollector()._run_command_check(check, "OMN-26121")
    assert ok, message
