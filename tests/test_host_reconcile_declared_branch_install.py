# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host reconcile judges the dispatch venv against the venv tool's pin target (OMN-27896).

A live declared branch install holds the venv on a commit the clone head does not have. That is not drift.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    run_git,
    setup_workspace,
)


def _branch_commit(root: Path) -> str:
    """A commit on a branch of the omnimarket clone that the clone head does not hold."""
    clone = root / "omnimarket"
    run_git(clone, "config", "user.name", "Fixture")
    run_git(clone, "config", "user.email", "fixture")
    run_git(clone, "switch", "-c", "unmerged")
    (clone / "tracked").write_text("unmerged\n")
    run_git(clone, "commit", "-am", "unmerged")
    commit = run_git(clone, "rev-parse", "HEAD")
    run_git(clone, "switch", "dev")
    return commit


def _declare(root: Path, commit: str, *, lasts_s: int) -> None:
    until = int(time.time()) + lasts_s
    (root / ".onex-dispatch-branch-install.json").write_text(
        json.dumps(
            {
                "schema": "dispatch-branch-install-v1",
                "branch": "unmerged",
                "commit": commit,
                "ticket": "OMN-27896",
                "declared_at": "2026-01-01T00:00:00Z",
                "until": "2026-01-01T00:00:00Z",
                "until_epoch": until,
            }
        )
    )


def _delegate_installs(root: Path, commit: str) -> None:
    (root / "omnibase_infra/scripts/reconcile-workspace-venvs.sh").write_text(
        f'printf "%s\\n" {commit} > "$2/.onex-dispatch-venv/lib/python3.12/site-packages/installed-commit"\n'
    )


def _omnimarket_verdict(root: Path) -> tuple[str, int]:
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(command(root))
    [surface] = [s for s in result.surfaces if s.surface == "venv:omnimarket"]
    return surface.verdict, result.exit_code


@pytest.mark.parametrize(
    ("lasts_s", "installed", "failed"),
    [
        pytest.param(3600, "declared", False, id="live-declaration-is-the-target"),
        pytest.param(-1, "declared", True, id="expired-declaration-falls-back-to-head"),
        pytest.param(3600, "other", True, id="another-commit-is-still-a-failure"),
    ],
)
def test_the_declared_branch_install_is_the_venv_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lasts_s: int,
    installed: str,
    failed: bool,
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    declared = _branch_commit(root)
    _declare(root, declared, lasts_s=lasts_s)
    _delegate_installs(root, declared if installed == "declared" else "f" * 40)

    verdict, exit_code = _omnimarket_verdict(root)

    assert (verdict == "DID_NOT_MOVE") is failed, verdict
    assert (exit_code != 0) is failed


def test_an_omnibase_infra_without_the_reader_leaves_the_clone_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    declared = _branch_commit(root)
    _declare(root, declared, lasts_s=3600)
    _delegate_installs(root, declared)
    monkeypatch.setitem(
        sys.modules,
        "omnibase_infra.handlers.venv_atomic_install.dispatch_branch_install",
        None,
    )

    verdict, exit_code = _omnimarket_verdict(root)

    assert verdict == "DID_NOT_MOVE"
    assert exit_code != 0
