# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26878: a check that runs ``onex`` resolves it on a minimal PATH.

The scheduled ticket closer's verifier ran contract checks such as ``onex lab-work run ...`` in a
subprocess whose PATH held no ``onex`` (the dispatch venv declares no ``onex`` console script), so
the check ended 127 and the ticket stayed open. The verifier binds ``onex`` to its own interpreter
in the declared form, ``<python> -m omnibase_core.cli.cli_commands``, as the ledger read command
does, and never leaves a file in a host directory.
"""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

MINIMAL_PATH = "/usr/bin:/bin"


def _check(command: str) -> dict[str, str]:
    return {"check_type": "command", "check_value": command}


def test_onex_resolves_with_a_minimal_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", MINIMAL_PATH)
    ok, message = EvidenceCollector()._run_command_check(
        _check("onex lab-work --help"), "OMN-26878"
    )
    assert ok, message
    assert "127" not in message


def test_the_shim_runs_the_verifier_interpreter_module_form(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", MINIMAL_PATH)
    ok, message = EvidenceCollector()._run_command_check(
        _check(
            "onex lab-work --help >/dev/null && "
            'tail -n 1 "$(command -v onex)" | grep -q omnibase_core.cli.cli_commands'
        ),
        "OMN-26878",
    )
    assert ok, message


def test_an_onex_already_on_the_path_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "onex"
    script.write_text('#!/bin/sh\ntest "$1" = declared\n', encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}:{MINIMAL_PATH}")
    ok, message = EvidenceCollector()._run_command_check(
        _check("onex declared"), "OMN-26878"
    )
    assert ok, message


def test_a_command_that_does_not_run_onex_gets_no_shim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PATH", MINIMAL_PATH)
    ok, message = EvidenceCollector()._run_command_check(
        _check("! command -v onex"), "OMN-26878"
    )
    assert ok, message
