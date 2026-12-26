# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open-change backfill stores no line that leaves a delivered label of its pull request out (OMN-28196 AC4)."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChange,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_open_change_backfill import (
    open_change_step,
)

pytestmark = pytest.mark.unit

CRITERIA = (
    "- [ ] AC1: the door refuses -- falsifier: pytest tests/a.py",
    "- [ ] AC2: integrated: the lab shows it -- falsifier: read the receipt",
)


def _git(clone: Path, *argv: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t", *argv],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _commit(clone: Path, path: str, text: str) -> str:
    target = clone / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    _git(clone, "add", path)
    _git(clone, "commit", "-qm", path)
    return _git(clone, "rev-parse", "HEAD")


@pytest.mark.parametrize(
    ("delivers", "stored"), [("[AC1, AC2]", False), ("[AC1]", True)]
)
def test_delivers_differs_open_change_backfill(
    tmp_path: Path, delivers: str, stored: bool
) -> None:
    clone = tmp_path / "pkg"
    clone.mkdir()
    _git(clone, "init", "-q")
    _commit(clone, "src/pkg/app.py", "x = 1\n")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    head = _commit(clone, "contracts/OMN-1.yaml", f"delivers: {delivers}\n")
    _commit(clone, "src/pkg/app.py", "x = 2\n")
    head = _git(clone, "rev-parse", "HEAD")
    state = tmp_path / "watcher.json"
    facts = {"state": "OPEN", "repo": "pkg", "base": "dev", "head_sha": head}
    state.write_text(json.dumps({"operator": "op", "prs": {"pkg#7": {"facts": facts}}}))
    now = datetime.now(UTC)
    (tmp_path / f"linear-{now:%Y-%m-%d}.json").write_text(
        json.dumps({"operator": "op-id", "issues": []})
    )
    change = ModelOpenChange(
        ref="pkg#7",
        repo="pkg",
        ticket="OMN-1",
        title="Change the thing",
        head_sha=head,
        head_ref="omn-1-thing",
        base="dev",
        conflicting=True,
        ticket_state="Backlog",
        criteria=CRITERIA,
        lane="q-pr-pkg-7",
    )
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: datetime.now(UTC),
        lease_ttl_seconds=600,
    )
    plan = SimpleNamespace(skipped={}, candidates=(change,))
    none: Any = SimpleNamespace(
        handle=lambda _: SimpleNamespace(skipped={}, repairs=())
    )
    step = open_change_step(
        queue,
        {
            "OMNI_HOME": str(tmp_path),
            "ONEX_PR_WATCHER_STATE": str(state),
            "ONEX_UMBRELLA_TICKETS": "OMN-999",
        },
        lambda: datetime.now(UTC),
        (tmp_path,),
        SimpleNamespace(handle=lambda _: plan),
        none,
        lambda *_: (),
    )
    names, skipped, unread = step((), now + timedelta(minutes=5), 1)
    assert unread == ()
    assert names == (("q-pr-pkg-7",) if stored else ()), skipped
    assert bool(queue.document("q-pr-pkg-7")) is stored
    if not stored:
        assert skipped == {"no-line-refused": 1}
