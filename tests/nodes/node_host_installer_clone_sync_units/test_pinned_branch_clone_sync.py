# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A clone-sync unit runs the full requested revision from a clean, durable checkout."""

from __future__ import annotations

import os
import plistlib
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.adapter_work_ledger_rows_reader import INTERPRETER_ENV
from omnimarket.nodes.node_host_installer_clone_sync_units.handlers.handler_clone_sync_units import (
    HandlerCloneSyncUnits,
    load_units,
    run_command,
)

from .test_host_clone_sync_units import UNITS, _request

pytestmark = pytest.mark.unit


def _git(project: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(project), *args],
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout.strip()


def _checkout(project: Path) -> str:
    project.mkdir()
    _git(project, "init", "-q", "-b", "branch")
    entry = project / str(load_units()[UNITS[0]]["entry_file"])
    entry.parent.mkdir(parents=True)
    entry.write_text("# branch tick\n", encoding="utf-8")
    _git(project, "add", str(entry.relative_to(project)))
    _git(
        project,
        "-c",
        "user.name=T",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-qm",
        "branch tick",
    )
    return _git(project, "rev-parse", "HEAD")


class BranchRunner:
    """Real git reads, with the host scheduler and interpreter probe recorded."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(list(argv))
        if argv[0] == "git":
            return run_command(argv)
        return subprocess.CompletedProcess(
            list(argv), 0, "NEXT onex-canonical-clone-sync.timer\n", ""
        )


@pytest.mark.parametrize("unit", UNITS)
def test_golden_the_unit_and_claim_reader_run_the_pinned_branch(
    tmp_path: Path, unit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = tmp_path / "branch"
    revision = _checkout(project)
    # The dispatched lane's git location must not make a read of this clone read the lane instead.
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "wrong.git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "wrong"))
    request = _request(tmp_path, unit).model_copy(
        update={"project_path": str(project), "expected_revision": revision}
    )
    result = HandlerCloneSyncUnits(BranchRunner()).handle(request)
    assert result.exit_code == 0, result.stderr
    assert result.project == str(project)
    assert result.revision == revision
    python = str(project / ".venv/bin/python")
    if unit.endswith("systemd"):
        text = result.rendered["onex-canonical-clone-sync.service"]
        assert f"ExecStart={python} -m " in text
        assert f"{INTERPRETER_ENV}={python} -m " in text
    else:
        plist = plistlib.loads(
            result.rendered["ai.omninode.canonical-clone-sync.plist"].encode()
        )
        assert plist["ProgramArguments"][0] == python
        assert plist["EnvironmentVariables"][INTERPRETER_ENV].startswith(
            python + " -m "
        )
    assert not (tmp_path / "home").exists(), "a dry run wrote no unit"


@pytest.mark.parametrize(
    "kind", ["wrong-revision", "unpinned", "modified", "untracked"]
)
def test_error_an_unproven_checkout_is_refused_without_changing_it(
    tmp_path: Path, kind: str
) -> None:
    project = tmp_path / "branch"
    revision = _checkout(project)
    expected = revision
    if kind == "wrong-revision":
        expected = "0" * 40
    elif kind == "unpinned":
        expected = ""
    elif kind == "modified":
        (project / str(load_units()[UNITS[0]]["entry_file"])).write_text(
            "saved local edit\n"
        )
    else:
        (project / "local-note").write_text("saved local note\n")
    before = {
        str(p.relative_to(project)): p.read_bytes()
        for p in project.rglob("*")
        if p.is_file() and ".git" not in p.parts
    }
    request = _request(tmp_path, UNITS[1], "install").model_copy(
        update={"project_path": str(project), "expected_revision": expected}
    )
    runner = BranchRunner()
    result = HandlerCloneSyncUnits(runner).handle(request)
    assert result.status == "refused", result
    assert result.exit_code != 0
    assert not (tmp_path / "home").exists()
    assert not any(call[0] in ("systemctl", "launchctl") for call in runner.calls)
    assert {
        str(p.relative_to(project)): p.read_bytes()
        for p in project.rglob("*")
        if p.is_file() and ".git" not in p.parts
    } == before


def test_error_a_linked_worktree_outside_the_worktree_directory_is_refused(
    tmp_path: Path,
) -> None:
    project = tmp_path / "branch"
    revision = _checkout(project)
    linked = tmp_path / "temporary-branch"
    _git(project, "worktree", "add", "--detach", str(linked), revision)
    request = _request(tmp_path, UNITS[1], "install").model_copy(
        update={"project_path": str(linked), "expected_revision": revision}
    )
    result = HandlerCloneSyncUnits(BranchRunner()).handle(request)
    assert result.status == "refused"
    assert "linked worktree" in result.stderr
    assert not (tmp_path / "home").exists()


def test_error_a_branch_probe_that_imports_another_revision_is_refused(
    tmp_path: Path,
) -> None:
    project = tmp_path / "branch"
    revision = _checkout(project)
    runner = BranchRunner()

    def wrong_import(argv: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if "-I" in argv:
            assert argv[-1] == str(project / "src")
            return subprocess.CompletedProcess(
                list(argv), 1, "", "module is not imported from the pinned checkout"
            )
        return runner(argv)

    request = _request(tmp_path, UNITS[1], "install").model_copy(
        update={"project_path": str(project), "expected_revision": revision}
    )
    result = HandlerCloneSyncUnits(wrong_import).handle(request)
    assert result.status == "refused"
    assert "not imported from the pinned checkout" in result.stderr
    assert not (tmp_path / "home").exists()
