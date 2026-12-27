# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill reads the integration pass from the floor_integration_rows projection, never from a markdown file.

The ledger file lived on one host and was appended by a model-run cron tick, so the plan step failed on every other lab
host. The publisher node (node_integration_reading_publish_effect) is the one writer; its pass reaches the
floor-integration-rows snapshot topic through node_projection_floor_integration, and any host that reaches the bus
reads it. These tests run with no integration markdown file anywhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.floor_projection import (
    InMemorySnapshotSource,
    integration_rows,
)
from omnimarket.models.model_bus_record import ModelBusRecord
from omnimarket.nodes.node_lab_fill_effect.handlers.handler_lab_fill_select import (
    HandlerLabFillSelect,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_work_sources import (
    ModelLabFillProjectionSource,
    ModelLabFillWorkSources,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_live_work import (
    LiveWorkSourceError,
    read_integration_rows,
    read_live_work,
)
from omnimarket.nodes.node_lab_fill_effect.runtime_lab_fill_tick import main

from .test_golden_chain_lab_fill_tick import _row, _tick
from .test_lab_fill_select import FakeLedgerRows
from .test_runtime_lab_fill_tick import (
    clock_at,
    write_snapshot,
    write_unit,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.floor-integration-rows.v1"  # onex-topic-allow: test fixture of the declared snapshot topic
NOW = 1_795_000_000.0
BOUND_S = 7200
AS_OF = "2026-12-09T20:00:00+00:00"


def _stamp(offset_s: float = 60) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(NOW - offset_s, UTC).isoformat()


def _publication(
    number: int,
    *,
    repo: str = "omnimarket",
    title: str = "OMN-26316: a merged change",
    state: str = "not_running",
    as_of: str | None = None,
) -> bytes:
    row = {
        "key": f"{repo}#{number}",
        "repository": repo,
        "number": number,
        "title": title,
        "merged_at": "2026-12-09T10:00:00+00:00",
        "target": "dev runtime",
        "state": state,
        "gap_class": "none" if state == "running" else "needs_unit",
        "step": "install the unit on the host",
        "merged": 1,
        "seen_running": int(state == "running"),
        "as_of": as_of or _stamp(),
    }
    return json.dumps(
        {"topic": TOPIC, "key": [row["key"]], "op": "upsert", "row": row}
    ).encode("utf-8")


def source(**changes: Any) -> ModelLabFillProjectionSource:
    values: dict[str, Any] = {
        "topic": TOPIC,
        "max_age_seconds": BOUND_S,
        "read_window_s": 1.0,
        "bus_lane": "dev",
    }
    values.update(changes)
    return ModelLabFillProjectionSource(**values)


def test_not_running_rows_with_a_ticket_become_work_rows() -> None:
    read = read_integration_rows(
        [
            _publication(1),
            _publication(2, state="running"),
            _publication(3, title="a merged change that names no ticket"),
        ],
        source(),
        now=NOW,
    )
    assert read.source == "integration-rows"
    assert [(r["ticket"], r["repo"], r["kind"]) for r in read.rows] == [
        ("OMN-26316", "omnimarket", "wiring")
    ]
    assert read.skipped == {"no-ticket": 1}
    assert str(read.rows[0]["goal"]).strip()


def test_only_the_newest_pass_is_read() -> None:
    """A row of an older pass that the newest no longer names is not work."""
    read = read_integration_rows(
        [_publication(1, as_of=_stamp(3000)), _publication(2, as_of=_stamp(60))],
        source(),
        now=NOW,
    )
    assert [r["id"] for r in read.rows] == ["nr-omnimarket-2"]


def test_a_topic_with_no_publication_refuses_with_the_source_named() -> None:
    """Failing control: a reader that returned no rows for an empty topic would read an unwritten pass as green."""
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_integration_rows([], source(), now=NOW)
    assert refusal.value.source == "integration-rows"
    assert refusal.value.absent is True
    assert refusal.value.bound_s == BOUND_S


def test_a_pass_older_than_its_bound_refuses() -> None:
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_integration_rows(
            [_publication(1, as_of=_stamp(BOUND_S + 100))], source(), now=NOW
        )
    assert refusal.value.source == "integration-rows"
    assert refusal.value.age_s == BOUND_S + 100
    assert "older than" in refusal.value.reason


def test_the_declared_source_is_read_through_the_publications_passed_in() -> None:
    sources = ModelLabFillWorkSources(
        integration_rows=source(), pr_watcher=None, goal_tickets=None
    )
    reads = read_live_work(
        sources, ("omnimarket",), now=NOW, integration_publications=[_publication(7)]
    )
    assert [r.source for r in reads] == ["integration-rows"]
    assert len(reads[0].rows) == 1
    with pytest.raises(LiveWorkSourceError):
        read_live_work(sources, ("omnimarket",), now=NOW)


def test_an_overlay_that_still_declares_the_ledger_file_loads_and_the_tick_refuses(
    tmp_path: Path,
) -> None:
    """The declared document still names the file: it must load (the main-branch load check), the pass must refuse."""
    declared = {
        "integration_ledger": {"path": "/x/ledger.md", "max_age_seconds": 5},
        "integration_rows": None,
        "pr_watcher": None,
        "goal_tickets": {"path": "/x/plans", "max_age_seconds": 5},
    }
    assert (
        ModelLabFillWorkSources.model_validate(declared).integration_ledger is not None
    )
    env = write_unit(tmp_path, work_sources=declared)
    write_snapshot(tmp_path)
    ticker, runner, _ = _tick([_row(1)])
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--state-dir", str(tmp_path / "state")],
        environ=env,
        clock=clock_at(0),
        selector=HandlerLabFillSelect(FakeLedgerRows()),
        ticker=ticker,
        snapshot_source=InMemorySnapshotSource(),
        stdout=out,
        stderr=err,
    )
    assert code == 69
    assert err.getvalue().splitlines()[0] == (
        "MISSING integration-rows age=absent bound=unknown"
    )
    assert "declare integration_rows" in err.getvalue()
    assert runner.calls == []


def test_the_plan_step_runs_on_a_host_with_no_markdown_file(tmp_path: Path) -> None:
    """The failure on h051: the plan step refused because the ledger file was absent there."""
    env = write_unit(
        tmp_path,
        work_sources={
            "integration_rows": source().model_dump(),
            "pr_watcher": None,
            "goal_tickets": None,
        },
    )
    write_snapshot(tmp_path)
    assert not list(tmp_path.rglob("*ledger*.md"))
    ticker, _runner, _ = _tick([_row(1)])
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--state-dir", str(tmp_path / "state"), "--plan"],
        environ=env,
        clock=clock_at(0),
        selector=HandlerLabFillSelect(FakeLedgerRows()),
        ticker=ticker,
        snapshot_source=InMemorySnapshotSource({TOPIC: [_publication(11)]}),
        stdout=out,
        stderr=err,
    )
    assert code == 0, err.getvalue()
    assert "integration-rows=1" in err.getvalue()
    assert json.loads(out.getvalue())["apply"] is True


def test_an_unwritten_projection_names_the_source_in_the_missing_line(
    tmp_path: Path,
) -> None:
    env = write_unit(
        tmp_path,
        work_sources={
            "integration_rows": source().model_dump(),
            "pr_watcher": None,
            "goal_tickets": None,
        },
    )
    write_snapshot(tmp_path)
    ticker, runner, _ = _tick([_row(1)])
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--state-dir", str(tmp_path / "state")],
        environ=env,
        clock=clock_at(0),
        selector=HandlerLabFillSelect(FakeLedgerRows()),
        ticker=ticker,
        snapshot_source=InMemorySnapshotSource(),
        stdout=out,
        stderr=err,
    )
    assert code == 69
    assert err.getvalue().splitlines()[0] == (
        f"MISSING integration-rows age=absent bound={BOUND_S}"
    )
    assert runner.calls == []


class _EndReader:
    """What a read by position to the topic's end answers: a tombstone arrives as an empty value."""

    def __init__(self, records: list[ModelBusRecord], delay_s: float = 0.0) -> None:
        self.records = records
        self.delay_s = delay_s

    async def read_to_end(self, topic: str) -> tuple[ModelBusRecord, ...]:
        assert topic == TOPIC
        await asyncio.sleep(self.delay_s)
        return tuple(self.records)


def _record(offset: int, key: str, value: bytes) -> ModelBusRecord:
    return ModelBusRecord(
        topic=TOPIC, partition=0, offset=offset, key=key.encode(), value=value
    )


def _bus_read(
    monkeypatch: pytest.MonkeyPatch, reader: _EndReader, *, window_s: float = 5.0
) -> Sequence[bytes]:
    """The production read, its bus one that cannot be subscribed to: a group join would raise."""

    @contextlib.asynccontextmanager
    async def open_bus(**_: object) -> AsyncIterator[object]:
        yield object()

    monkeypatch.setattr(integration_rows, "open_lane_bus", open_bus)
    monkeypatch.setattr(
        integration_rows, "bind_bus_record_reader", lambda _: reader, raising=False
    )
    return integration_rows.read_integration_publications(
        topic=TOPIC,
        bus_lane="dev",
        kafka_bootstrap=None,
        root=None,
        window_s=window_s,
    )


def test_the_bus_read_takes_a_tombstone_as_a_delete_and_joins_no_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OMN-19998: a tombstone on the compacted topic left a group read rewound at one offset, holding no row."""
    reader = _EndReader(
        [
            _record(0, "omnimarket#1", _publication(1, title="OMN-1: first")),
            _record(1, "omnimarket#2", _publication(2)),
            _record(2, "omnimarket#2", b""),
            _record(3, "omnimarket#1", _publication(1, title="OMN-1: again")),
            _record(4, "omnimarket#3", b""),
        ]
    )
    held = _bus_read(monkeypatch, reader)
    assert [json.loads(raw)["row"]["title"] for raw in held] == ["OMN-1: again"]


def test_the_bus_read_stops_at_its_declared_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(TimeoutError):
        _bus_read(monkeypatch, _EndReader([], delay_s=5.0), window_s=0.05)
