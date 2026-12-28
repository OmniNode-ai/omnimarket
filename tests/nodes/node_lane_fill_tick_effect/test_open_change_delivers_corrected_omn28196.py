# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open-change backfill stores each continued line with its head's open labels (OMN-28196 AC4)."""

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
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_open_change_backfill import (
    HandlerOpenChangeBackfill,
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
    "- [ ] AC2: the door says why -- falsifier: pytest tests/a.py",
    "- [ ] AC3: integrated: the lab shows it -- falsifier: read the receipt",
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
    ("delivers", "want"),
    [
        ("[AC1, AC2]", "AC1, AC2"),
        ("[AC1, AC3]", "AC1, AC3"),
        ("[AC1]", "AC1"),
        ("[AC1, AC9]", "AC1"),
    ],
)
def test_delivers_corrected_open_change_backfill(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], delivers: str, want: str
) -> None:
    clone = tmp_path / "pkg"
    clone.mkdir()
    _git(clone, "init", "-q")
    _commit(clone, "src/pkg/app.py", "x = 1\n")
    _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _commit(clone, "contracts/OMN-1.yaml", f"delivers: {delivers}\n")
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
    assert names == ("q-pr-pkg-7",), skipped
    brief = (queue.document("q-pr-pkg-7") or "").split("\t")[5]
    assert f"\nhead-delivers: {want}\n" in brief.replace("\\n", "\n") + "\n"
    printed = "AC9 is not a criterion of the ticket" in capsys.readouterr().err
    assert printed is ("AC9" in delivers)


LANE_REF = "pkg#7"
CLAIMED_WITH_EXEMPT = "kind: code\\nproves: AC2\\nhead-delivers: AC2"
CLAIMED_EMPTY_EXEMPT = "kind: code\\nproves: AC2\\nhead-delivers: none"
UNSET = object()


class _BarrierStore(InMemoryFloorStateStore):
    """Runs ``arrives`` once, at the write of the lane's line: after selection, before the enqueue lands."""

    arrives: Any = None

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        if self.arrives is not None and key.startswith("workqueue:document:q-pr-"):
            arrives, self.arrives = self.arrives, None
            arrives()
        return super().compare_and_set(key, expected_version, new_version, payload)


class BackfillFixture:
    """The backfill step over a real selector, a real queue and a clone whose head delivers AC1."""

    def __init__(self, tmp_path: Path, description: object) -> None:
        clone = tmp_path / "pkg"
        clone.mkdir()
        _git(clone, "init", "-q")
        _commit(clone, "src/pkg/app.py", "x = 1\n")
        _git(clone, "update-ref", "refs/remotes/origin/dev", "HEAD")
        _commit(clone, "contracts/OMN-1.yaml", "delivers: [AC1]\n")
        _commit(clone, "src/pkg/app.py", "x = 2\n")
        head = _git(clone, "rev-parse", "HEAD")
        facts = {
            "state": "OPEN",
            "base": "dev",
            "head_sha": head,
            "author": "op",
            "title": "OMN-1 change the thing",
        }
        record = {"facts": facts, "review": {"merge_state": "DIRTY"}}
        state = tmp_path / "watcher.json"
        state.write_text(json.dumps({"operator": "op", "prs": {LANE_REF: record}}))
        issue: dict[str, Any] = {"id": "OMN-1", "status": "Backlog"}
        if description is not UNSET:
            issue["description"] = description
        now = datetime.now(UTC)
        (tmp_path / f"linear-{now:%Y-%m-%d}.json").write_text(
            json.dumps({"operator": "op-id", "issues": [issue]})
        )
        self.store = _BarrierStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
        )
        none: Any = SimpleNamespace(
            handle=lambda _: SimpleNamespace(skipped={}, repairs=())
        )
        self.lane = f"q-pr-pkg-7-{head[:8]}"
        self.step = open_change_step(
            self.queue,
            {
                "OMNI_HOME": str(tmp_path),
                "ONEX_PR_WATCHER_STATE": str(state),
                "ONEX_UMBRELLA_TICKETS": "OMN-999",
            },
            lambda: datetime.now(UTC),
            (tmp_path,),
            HandlerOpenChangeBackfill(),
            none,
            lambda *_: (),
        )

    def run(self) -> tuple[tuple[str, ...], dict[str, int]]:
        names, skipped, unread = self.step(
            (), datetime.now(UTC) + timedelta(minutes=5), 1
        )
        assert unread == ()
        return names, skipped

    def line(self, brief: str) -> str:
        return "\t".join((self.lane, "OMN-1", "pkg", "lab", LANE_REF, brief, "sonnet"))

    def claim(self, brief: str) -> None:
        """Another door stores the lane's line and a placer claims it."""
        self.queue.enqueue_documents({self.lane: self.line(brief)})
        assert self.queue.lease(self.lane, "run-1")
        assert self.queue.complete(self.lane, "run-1")


DESCRIPTION = "\n".join(CRITERIA)
