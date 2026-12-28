# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load retires the older waiting copy of a job when a newer copy is loaded (OMN-28167)."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    STATE_REFUSED,
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit


def _line(name: str, ticket: int = 1, pr: str = "-") -> str:
    brief = "\\n".join(["Read at: 2026-12-14T19:00:00Z", "kind: analysis", "go on"])
    return "\t".join([name, f"OMN-{ticket}", "omnimarket", "-", pr, brief, "sonnet"])


def _load(root: Path, store: InMemoryFloorStateStore, *lines: str) -> int:
    source = root / "queue.tsv"
    source.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    argv = ["queue-load", "--file", str(source), "--registry-root", str(root)]
    return fill.run_verb(parser.parse_args(argv), store=store, environ={})


def _queue(store: InMemoryFloorStateStore) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )


def test_newer_copy_retires_the_older_waiting_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    older, newer = "q-job7-0335", "q-job7-0430"
    assert _load(tmp_path, store, _line(older)) == 0
    queue = _queue(store)
    # The older copy was leased first and found no host.
    assert queue.lease(older, "placer")
    assert queue.release(older, "placer", "no host")
    capsys.readouterr()

    assert _load(tmp_path, store, _line(newer)) == 0

    row = queue.row(older)
    assert row is not None
    assert row["state"] == STATE_REFUSED
    assert row["reason"] == f"retired: newer copy {newer} of the same job was loaded"
    assert queue.pending() == (newer,)
    assert json.loads(capsys.readouterr().out)["retired"] == {older: newer}


def test_leased_finished_and_other_jobs_are_left(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    leased, done = "q-job7-0100", "q-job7-0200"
    others = ("q-job8-0300", "q-job7-0310", "q-job7-0320")
    assert (
        _load(
            tmp_path,
            store,
            _line(others[0]),
            _line(others[1], ticket=2),
            _line(others[2], pr="omnimarket#1"),
        )
        == 0
    )
    queue = _queue(store)
    for name in (leased, done):
        queue.enqueue_documents({name: _line(name)})
        assert queue.lease(name, "placer")
    assert queue.complete(done, "placer")

    assert _load(tmp_path, store, _line("q-job7-0430")) == 0

    rows = queue.rows()
    assert rows[leased]["state"] == "leased"
    assert rows[done]["state"] == "done"
    assert all(rows[name] == {} for name in others)
