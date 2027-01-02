# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The whole workflow over the host steps, with the commands recorded (OMN-28946)."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from unittest.mock import patch
from uuid import UUID

import pytest

import omnimarket.nodes.node_red_check_repair_step_effect.handlers.handler_red_check_repair_step as step_module
from omnimarket.models.red_check_repair.model_red_check_reducer import (
    ModelRedCheckState,
)
from omnimarket.models.red_check_repair.model_red_check_repair_request import (
    ModelRedCheckRepairRequest,
)
from omnimarket.nodes.node_red_check_repair_orchestrator import (
    HandlerRedCheckRepairOrchestrator,
)


class Commands:
    """Stands in for git, the named test and the ``onex`` commands."""

    def __init__(
        self,
        green_after: int = 1,
        verdict: str = "ACCEPT",
        unpinned: str = "",
        push_rc: int = 0,
        commit_rc: int = 0,
        changed: tuple[str, ...] = ("src/pkg/x.py",),
    ) -> None:
        self.green_after = green_after
        self.verdict = verdict
        self.unpinned = unpinned
        self.push_rc = push_rc
        self.commit_rc = commit_rc
        self.changed = changed
        self.calls: list[tuple[str, ...]] = []
        self.edits = 0

    def __call__(
        self, argv: Sequence[str], cwd: str, **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        call = tuple(argv)
        self.calls.append(call)
        out, err, rc = "", "", 0
        if call[0] == "pytest":
            if self.edits < self.green_after:
                out, rc = f"{cwd}/src/pkg/x.py:3: AssertionError", 1
        elif call[:2] == ("git", "ls-files"):
            out = "src/pkg/x.py\ntests/test_x.py\n"
        elif call[:2] == ("git", "commit"):
            rc, err = self.commit_rc, "hook refused"
        elif call[:2] == ("git", "rev-parse"):
            out = "abc1234\n"
        elif call[:2] == ("git", "push"):
            rc, err = self.push_rc, "rejected"
        elif call[1] == "code-edit":
            backend = call[call.index("--backend-id") + 1]
            if backend == self.unpinned:
                err, rc = "Error: cannot pin turns: unknown backend", 1
            else:
                self.edits += 1
                out = json.dumps(
                    {"status": "accepted", "changed_paths": list(self.changed)}
                )
        elif call[1] == "delegate":
            out = f"{self.verdict}\nreason"
        return subprocess.CompletedProcess(list(argv), rc, out, err)

    def fake_push(self, tree: Path, head_ref: str, count: int) -> tuple[str, str]:
        argv = ("git", "push", "--quiet", "origin", f"HEAD:refs/heads/{head_ref}")
        self.calls.append(argv)
        return ("refused", "rejected") if self.push_rc else ("healed", "pushed")


def run(
    tmp_path: Path, commands: Commands, branch: str = "omn-1-x"
) -> ModelRedCheckState:
    (tmp_path / "w").mkdir(exist_ok=True)
    request = ModelRedCheckRepairRequest(
        run_id=UUID("22222222-2222-2222-2222-222222222222"),
        ticket="OMN-28946",
        caller_lane="lane",
        check_name="tests",
        worktree=str(tmp_path / "w"),
        branch=branch,
        test_argv=("pytest", "tests/test_x.py"),
        lab_backend_id="lab-rung",
        sonnet_backend_id="sonnet-rung",
        state_root=str(tmp_path / "state"),
    )
    with (
        patch.object(subprocess, "run", commands),
        patch.object(
            step_module.LocalCloneContractGit, "push", side_effect=commands.fake_push
        ),
    ):
        return HandlerRedCheckRepairOrchestrator().handle(request)


def backends(commands: Commands) -> list[str]:
    return [c[c.index("--backend-id") + 1] for c in commands.calls if "code-edit" in c]


def test_a_repaired_red_is_pushed_read_once_and_recorded(tmp_path: Path) -> None:
    commands = Commands()
    state = run(tmp_path, commands)
    assert state.outcome == "repaired"
    assert state.writable == ("src/pkg/x.py",)
    assert state.context == ("tests/test_x.py",)
    assert (
        "git",
        "push",
        "--quiet",
        "origin",
        "HEAD:refs/heads/omn-1-x",
    ) in commands.calls
    assert sum("delegate" in c for c in commands.calls) == 1
    record = tmp_path / "state" / "22222222-2222-2222-2222-222222222222.outcome.json"
    assert json.loads(record.read_text())["outcome"] == "repaired"


def test_the_third_try_is_pinned_to_the_sonnet_route(tmp_path: Path) -> None:
    commands = Commands(green_after=3)
    assert run(tmp_path, commands).outcome == "repaired"
    assert backends(commands) == ["lab-rung", "lab-rung", "sonnet-rung"]


def test_an_unresolved_route_ends_the_run_without_another_try(tmp_path: Path) -> None:
    commands = Commands(green_after=9, unpinned="sonnet-rung")
    assert run(tmp_path, commands).outcome == "route_missing"
    assert backends(commands) == ["lab-rung", "lab-rung", "sonnet-rung"]
    assert not any(c[:2] == ("git", "push") for c in commands.calls)


@pytest.mark.parametrize(
    ("commands", "branch", "outcome"),
    [
        (Commands(push_rc=1), "omn-1-x", "push_failed"),
        (Commands(), "dev", "push_failed"),
        (Commands(verdict="REFUSE"), "omn-1-x", "reading_refused"),
        (Commands(green_after=0), "omn-1-x", "not_red"),
    ],
)
def test_a_stop_on_the_host_is_named(
    tmp_path: Path, commands: Commands, branch: str, outcome: str
) -> None:
    assert run(tmp_path, commands, branch).outcome == outcome


def test_a_failed_command_stops_the_push_and_names_it(tmp_path: Path) -> None:
    commands = Commands(commit_rc=1)
    state = run(tmp_path, commands)
    assert state.outcome == "push_failed"
    assert "git commit exited 1: hook refused" in state.detail
    assert not any(c[:2] == ("git", "push") for c in commands.calls)
