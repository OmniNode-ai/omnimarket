# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The duplicate guard brings a branch pushed from another host into its clone before it reads it (OMN-27013).

Two real repositories and a bare origin: a branch is pushed to the origin from a second clone, and the guard runs
against a first clone that never fetched it. Nothing is mocked.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.model_pr_duplicate_guard import ModelPrDuplicateGuardRequest
from omnimarket.nodes.node_pr_duplicate_snapshot_effect.handlers.handler_pr_duplicate_snapshot import (
    DuplicateGuardUncheckedError,
    read_request,
)
from tests.helpers.fake_ledger_rows import FakeLedgerRows
from tests.unit.handlers.scm.test_scm_duplicate_guard import commit_edit, git

pytestmark = pytest.mark.unit

BRANCH = "omn-27013-pushed-elsewhere"


class Remote:
    def __init__(self, tmp_path: Path) -> None:
        self.origin = tmp_path / "origin.git"
        seed = tmp_path / "seed"
        git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(self.origin))
        git(tmp_path, "init", "-q", "-b", "dev", str(seed))
        (seed / "src").mkdir()
        (seed / "src" / "metrics.py").write_text(
            "".join(f"line {n}\n" for n in range(1, 21))
        )
        git(seed, "add", "-A")
        git(seed, "commit", "-qm", "base")
        git(seed, "remote", "add", "origin", str(self.origin))
        git(seed, "push", "-q", "origin", "dev")
        # The first clone is made before the branch exists on the origin and never fetches it.
        self.first = tmp_path / "first"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.first))
        self.second = tmp_path / "second"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.second))
        git(self.second, "checkout", "-q", "-b", BRANCH, "origin/dev")
        commit_edit(self.second, "src/metrics.py", 7, "changed on another host")
        git(self.second, "push", "-q", "origin", BRANCH)
        self.empty = tmp_path / "not-a-checkout"
        self.empty.mkdir()
        self.state = tmp_path / "watcher.json"
        self.state.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "last_tick": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "prs": {},
                }
            )
        )


def _read(
    remote: Remote, branch: str, ledger_rows: FakeLedgerRows
) -> ModelPrDuplicateGuardRequest:
    return read_request(
        repo="OmniNode-ai/omnimarket",
        head_ref=branch,
        base="dev",
        title="t",
        body="",
        lane="lane-x",
        cause=None,
        watcher_state=remote.state,
        ledger_reader=ledger_rows,
        clone=remote.first,
        worktree=remote.empty,
    )


@pytest.fixture
def remote(tmp_path: Path) -> Remote:
    return Remote(tmp_path)


def test_branch_pushed_from_another_host_is_read_after_the_guard_fetches_it(
    remote: Remote, ledger_rows: FakeLedgerRows
) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        git(remote.first, "rev-parse", "--verify", f"refs/remotes/origin/{BRANCH}")
    request = _read(remote, BRANCH, ledger_rows)
    assert request.touch is not None
    assert [(f.path, f.spans) for f in request.touch.files] == [
        ("src/metrics.py", ((7, 7),))
    ]


def test_branch_absent_from_origin_is_still_unchecked(
    remote: Remote, ledger_rows: FakeLedgerRows
) -> None:
    with pytest.raises(DuplicateGuardUncheckedError):
        _read(remote, "omn-27013-never-pushed", ledger_rows)
