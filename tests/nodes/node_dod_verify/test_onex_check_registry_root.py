# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An ``onex`` check in a clone under the registry root gets that root (OMN-26771).

The ``onex`` launcher looks for its dispatch environment at
``$OMNIBASE_PATH/.onex-dispatch-venv``. The verifier set ``OMNIBASE_PATH`` to the
directory a lab-work check runs in, so a check that ran in a product clone under
the registry root looked inside the clone and was refused.

The stand-in ``onex`` below behaves like the launcher: it records the root it was
handed and exits non-zero unless the dispatch environment is there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-26771"
ROOT_ENV = "OMNIBASE_PATH"
UNSET = "<unset>"
LAB_WORK = "onex lab-work run"
PLAIN_ONEX = "onex node node_example"


class _Workspace:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = tmp_path / "registry"
        self.clone = self.root / "omnimarket"
        self.clone.mkdir(parents=True)
        (self.root / ".onex-dispatch-venv").mkdir()
        self.outside = tmp_path / "hosted-checkout"
        self.outside.mkdir()
        self.seen = tmp_path / "seen-root"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        onex = bin_dir / "onex"
        onex.write_text(
            "#!/bin/sh\n"
            f"printf '%s' \"${{{ROOT_ENV}:-{UNSET}}}\" > '{self.seen}'\n"
            f'test -d "${ROOT_ENV}/.onex-dispatch-venv"\n',
            encoding="utf-8",
        )
        onex.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
        monkeypatch.setenv("OMNI_HOME", str(self.root))
        monkeypatch.delenv(ROOT_ENV, raising=False)

    def run(self, command: str, cwd: str | None = None) -> tuple[bool, str]:
        check = {"check_type": "command", "check_value": command}
        if cwd is not None:
            check["cwd"] = cwd
        ok, _message = EvidenceCollector()._run_command_check(check, TICKET)
        return ok, self.seen.read_text(encoding="utf-8")


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Workspace:
    return _Workspace(tmp_path, monkeypatch)


@pytest.mark.parametrize("command", [LAB_WORK, PLAIN_ONEX])
def test_check_in_a_clone_gets_the_registry_root(
    workspace: _Workspace, command: str
) -> None:
    ok, seen = workspace.run(command, cwd="${OMNI_HOME}/omnimarket")
    assert seen == str(workspace.root)
    assert ok


def test_check_in_a_worktree_under_the_root_gets_the_registry_root(
    workspace: _Workspace,
) -> None:
    (workspace.root / "omni_worktrees" / TICKET / "omnimarket").mkdir(parents=True)
    ok, seen = workspace.run(
        LAB_WORK, cwd=f"${{OMNI_HOME}}/omni_worktrees/{TICKET}/omnimarket"
    )
    assert seen == str(workspace.root)
    assert ok


@pytest.mark.parametrize("command", [LAB_WORK, PLAIN_ONEX])
def test_a_root_the_caller_set_stays(
    workspace: _Workspace, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    monkeypatch.setenv(ROOT_ENV, str(workspace.outside))
    ok, seen = workspace.run(command, cwd="${OMNI_HOME}/omnimarket")
    assert seen == str(workspace.outside)
    assert not ok, "the stand-in finds no dispatch environment in the caller's root"


def test_lab_work_check_outside_the_root_keeps_its_run_directory(
    workspace: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(workspace.outside)
    _ok, seen = workspace.run(LAB_WORK)
    assert seen == str(workspace.outside)


def test_other_onex_check_outside_the_root_is_handed_no_root(
    workspace: _Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(workspace.outside)
    _ok, seen = workspace.run(PLAIN_ONEX)
    assert seen == UNSET
