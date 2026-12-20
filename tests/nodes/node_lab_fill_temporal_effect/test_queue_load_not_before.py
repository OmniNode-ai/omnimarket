# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27717: ``queue-load --not-before`` and floor-fill ``import --not-before`` queue a line for a later time."""

from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
    main as import_main,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

READ = "2026-12-16T03:00:00Z"


def _line() -> str:
    brief = f"fix it\nRead at: {READ}\nkind: analysis"
    return "\t".join(
        ("q-wait", "OMN-9", "omnimarket", "lab", "-", brief.replace("\n", "\\n"), "")
    )


def _run(argv: list[str], store: InMemoryFloorStateStore) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    return fill.run_verb(parser.parse_args(argv), store=store, environ={})


def _load(tmp_path: Path, store: InMemoryFloorStateStore, *flags: str) -> int:
    source = tmp_path / "queue.tsv"
    source.write_text(_line() + "\n", encoding="utf-8")
    return _run(
        ["queue-load", "--file", str(source), "--registry-root", str(tmp_path), *flags],
        store,
    )


def _queue_at(
    store: InMemoryFloorStateStore, moment: datetime
) -> HandlerFloorFillWorkQueue:
    return HandlerFloorFillWorkQueue(
        store=store, now=lambda: moment, lease_ttl_seconds=600
    )


def test_queue_load_not_before_gates_lease(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    gate = (datetime.now(UTC) + timedelta(minutes=5)).replace(microsecond=0)
    assert _load(tmp_path, store, "--not-before", gate.isoformat()) == 0
    row = _queue_at(store, gate).row("q-wait")
    assert row is not None
    assert row["state"] == "released"
    assert row["not_before"] == gate.isoformat()
    before = _queue_at(store, gate - timedelta(seconds=1))
    assert before.lease("q-wait", "placer") is False
    assert _queue_at(store, gate).lease("q-wait", "placer") is True


def test_queue_load_not_before_requires_utc_offset(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    assert (
        _load(tmp_path, store, "--not-before", "2026-12-21T03:00:00")
        == fill.EXIT_LINE_REFUSED
    )
    assert "not_before-needs-utc-offset" in capsys.readouterr().err
    assert _queue_at(store, datetime.now(UTC)).row("q-wait") is None


def test_queue_load_not_before_is_refused_with_held(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    code = _load(tmp_path, store, "--held", "--not-before", "2026-12-21T03:00:00+00:00")
    assert code == fill.EXIT_LINE_REFUSED
    assert "not_before-with-held" in capsys.readouterr().err


def test_queue_load_not_before_unreadable_time_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    assert _load(tmp_path, store, "--not-before", "soon") == fill.EXIT_LINE_REFUSED
    assert "not_before" in capsys.readouterr().err


def test_floor_fill_import_not_before_gates_lease(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    source = tmp_path / "keys.txt"
    source.write_text("lane-x\n", encoding="utf-8")
    gate = (datetime.now(UTC) + timedelta(minutes=5)).replace(microsecond=0)
    argv = ["import", "--file", str(source), "--not-before", gate.isoformat()]
    assert import_main(argv, store=store) == 0
    assert _queue_at(store, gate - timedelta(seconds=1)).lease("lane-x", "p") is False
    assert _queue_at(store, gate).lease("lane-x", "p") is True


def test_floor_fill_import_not_before_requires_utc_offset(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    source = tmp_path / "keys.txt"
    source.write_text("lane-x\n", encoding="utf-8")
    argv = ["import", "--file", str(source), "--not-before", "2026-12-21T03:00:00"]
    assert import_main(argv, store=store) != 0
    assert _queue_at(store, datetime.now(UTC)).row("lane-x") is None
