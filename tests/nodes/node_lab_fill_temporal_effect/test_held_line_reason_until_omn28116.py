# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A held queue line says why it is held and until when, and the hold ends by itself (OMN-28116 AC25).

A line stored ``--held`` kept only its state: nothing printed why it waited, and only a hand ``queue-activate``
ever cleared it, so lines stayed held after the lane that knew why had ended.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

LANE = "q-held"
REASON = "waits for the manifest change to merge"
LINES = f"{LANE}\tOMN-1\tomnimarket\tlab\t-\tgo on\\nkind: analysis\\nRead at: 2026-12-14T19:00:00Z\tsonnet\n"


def _run(argv: list[str], store: InMemoryFloorStateStore) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    return fill.run_verb(parser.parse_args(argv), store=store, environ={})


def _at(offset: timedelta) -> str:
    return (datetime.now(UTC) + offset).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load(tmp_path: Path, store: InMemoryFloorStateStore, *extra: str) -> int:
    source = tmp_path / "queue.tsv"
    source.write_text(LINES, encoding="utf-8")
    return _run(
        [
            "queue-load",
            "--file",
            str(source),
            "--registry-root",
            str(tmp_path),
            *extra,
        ],
        store,
    )


def _read(
    tmp_path: Path,
    store: InMemoryFloorStateStore,
    capsys: pytest.CaptureFixture[str],
) -> dict[str, Any]:
    capsys.readouterr()
    assert (
        _run(["queue-read", "--reasons", "--registry-root", str(tmp_path)], store) == 0
    )
    answer: dict[str, Any] = json.loads(capsys.readouterr().out)
    return answer


def _queue(store: InMemoryFloorStateStore, now: datetime) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: now, lease_ttl_seconds=600
    )


@pytest.mark.parametrize(
    "extra",
    [
        ("--held",),
        ("--held", "--reason", REASON),
        ("--held", "--until", "2099-01-01T00:00:00Z"),
        ("--held", "--reason", " ", "--until", "2099-01-01T00:00:00Z"),
        ("--held", "--reason", REASON, "--until", "2001-01-01T00:00:00Z"),
        ("--held", "--reason", REASON, "--until", "2099-01-01T00:00:00"),
        ("--held", "--reason", REASON, "--until", "tomorrow"),
        ("--reason", REASON, "--until", "2099-01-01T00:00:00Z"),
    ],
)
def test_a_hold_without_a_reason_and_a_future_end_stores_nothing(
    tmp_path: Path, extra: tuple[str, ...]
) -> None:
    store = InMemoryFloorStateStore()
    assert _load(tmp_path, store, *extra) == fill.EXIT_LINE_REFUSED
    assert _queue(store, datetime.now(UTC)).rows() == {}


def test_a_held_line_is_read_with_its_reason_and_is_leased_once_its_time_passed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    until = _at(timedelta(hours=2))
    assert _load(tmp_path, store, "--held", "--reason", REASON, "--until", until) == 0

    read = _read(tmp_path, store, capsys)
    assert read["counts"] == {"held": 1}
    assert REASON in read["reasons"][LANE]
    assert until[:-1] in read["reasons"][LANE]

    before = _queue(store, datetime.now(UTC) + timedelta(hours=1))
    assert before.pending() == ()
    assert not before.lease(LANE, "placer")

    after = _queue(store, datetime.now(UTC) + timedelta(hours=3))
    assert after.pending() == (LANE,)
    assert after.lease(LANE, "placer")


def test_loading_a_held_line_again_replaces_its_reason_and_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    for reason, hours in (("first", 1), ("second", 5)):
        until = _at(timedelta(hours=hours))
        assert (
            _load(tmp_path, store, "--held", "--reason", reason, "--until", until) == 0
        )
    assert "second" in _read(tmp_path, store, capsys)["reasons"][LANE]
    assert _queue(store, datetime.now(UTC) + timedelta(hours=3)).pending() == ()


def test_a_line_held_before_this_change_stays_held_and_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    _queue(store, datetime.now(UTC)).enqueue_documents({LANE: "work"}, held=True)
    assert _read(tmp_path, store, capsys)["reasons"][LANE] == "held: no reason stored"
    assert _queue(store, datetime.now(UTC) + timedelta(days=30)).pending() == ()
