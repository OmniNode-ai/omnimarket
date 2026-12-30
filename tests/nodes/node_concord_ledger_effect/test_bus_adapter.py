# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus side of the Concord pass: a ledger read is whole or an error, and a bus error names no text."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from omnimarket.delegated_test_loop import lane_bus
from omnimarket.handlers.overlay_store import bus_opener
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.models.work_ledger_query import ModelWorkLedgerQueryResult
from omnimarket.nodes.node_concord_ledger_effect.handlers import handler_concord_ledger
from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    BusConcordLedger,
    HandlerConcordLedger,
    load_settings,
    open_bus_ledger,
)
from omnimarket.nodes.node_concord_ledger_effect.models.model_concord_ledger import (
    EnumConcordLedgerMode,
    ModelConcordLedgerRequest,
    ModelConcordLedgerResult,
    ModelConcordMessageRecorded,
)
from omnimarket.nodes.node_concord_ledger_effect.protocols import (
    ConcordLedgerBusError,
    ConcordLedgerUnreadableError,
)
from omnimarket.nodes.node_lab_alarm.protocols import ProjectionUnreadableError
from omnimarket.work_ledger_bus.bus import WorkLedgerAppendHost
from tests.nodes.node_concord_ledger_effect.support import (
    Concord,
    Ledger,
    message,
    overrides,
)

pytestmark = pytest.mark.unit

_ROW = "2026-12-30T03:00:00Z | STATUS | lane=concord-ledger | concord_message=m1"
_RECORDED_TOPIC = "onex.evt.omnimarket.concord-message-recorded.v1"


class _Terminal:
    def __init__(self, payload: dict[str, Any], failed: bool) -> None:
        self.payload = payload
        self.failed = failed


_NEWEST = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
_OLDEST_SENT = datetime(2026, 12, 30, 1, 0, tzinfo=UTC)


def _latest(*stamps: datetime, **more: Any) -> dict[str, Any]:
    """A latest-state answer: the node's newest row at each stamp."""
    entries = [
        {
            "subject_kind": "lane",
            "subject": "concord-ledger",
            "row_type": "STATUS",
            "row_id": f"r{index}",
            "at": stamp,
        }
        for index, stamp in enumerate(stamps)
    ]
    return {"query": "latest-state", "latest": entries, **more}


class _Query:
    """Answers each request with the next page it was given; the first is the latest-state read."""

    def __init__(self, *pages: dict[str, Any], failed: bool = False) -> None:
        self.pages = list(pages)
        self.failed = failed
        self.requests: list[Any] = []

    def ask(self, request: Any, correlation_id: UUID) -> _Terminal:
        self.requests.append(request)
        if not self.pages:
            raise ProjectionUnreadableError("no answer")
        page = self.pages.pop(0)
        answer = ModelWorkLedgerQueryResult.model_validate(
            {
                "correlation_id": correlation_id,
                "query": "rows",
                "window_since": None,
                "window_until": datetime.now(UTC),
                **page,
            }
        )
        return _Terminal(answer.model_dump(mode="json"), self.failed)


def _lines(text: str, **more: Any) -> dict[str, Any]:
    return {"lines": [text], **more}


@pytest_asyncio.fixture
async def bus() -> AsyncIterator[Any]:
    async with open_lane_bus(
        bus="inmemory", lane=None, kafka_bootstrap=None, root=None
    ) as opened:
        yield opened


def _ledger(query: Any, bus: Any, **overrides: Any) -> BusConcordLedger:
    return BusConcordLedger(
        bus=bus,
        principal="made-up",
        topic="onex.evt.made.up.v1",
        settings=load_settings().model_copy(update=overrides),
        query=query,
    )


@pytest_asyncio.fixture
async def subscriber(
    tmp_path: Path, bus: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Ledger, WorkLedgerAppendHost, list[str]]]:
    """Run both writes through the bus while the read projection stays empty."""
    ledger = Ledger(tmp_path)
    host = WorkLedgerAppendHost(bus, ledger.host, writer_principals=[ledger.writer])
    deliveries: list[str] = []

    async def take(received: Any) -> None:
        deliveries.append(json.loads(received.value)["payload"]["message_id"])

    @asynccontextmanager
    async def opener(**_kwargs: Any) -> AsyncIterator[object]:
        yield bus

    monkeypatch.setattr(bus_opener, "open_lane_bus", opener)
    monkeypatch.setattr(lane_bus, "bound_lane_principal", lambda: ledger.writer)
    monkeypatch.setattr(
        handler_concord_ledger, "BusQueryCaller", lambda *_: _Query(_latest())
    )
    await bus.subscribe_ungrouped(_RECORDED_TOPIC, take)
    await host.start()
    try:
        yield ledger, host, deliveries
    finally:
        await host.stop()


async def _record(concord: Concord) -> ModelConcordLedgerResult:
    return await HandlerConcordLedger().handle(
        ModelConcordLedgerRequest(
            mode=EnumConcordLedgerMode.RECORD,
            settings=overrides(concord, bus_timeout_seconds=2),
        )
    )


async def test_one_row_per_message_beyond_200_at_the_subscriber(
    tmp_path: Path, subscriber: tuple[Ledger, WorkLedgerAppendHost, list[str]]
) -> None:
    ledger, _, deliveries = subscriber
    ids = [f"item-{i}" for i in range(201)]
    concord = Concord(tmp_path, [message(i, "hello") for i in ids])

    first = await _record(concord)
    assert first.status == "ok", first.error
    assert deliveries == ids
    assert first.recorded == tuple(ids)
    assert first.missing == ()
    rows = ledger.rows()
    assert len(rows) == len(ids)
    assert all(
        f" | concord_message={i} | " in row for i, row in zip(ids, rows, strict=True)
    )

    second = await _record(concord)
    assert second.status == "ok", second.error
    assert deliveries == ids
    assert second.recorded == second.missing == ()
    assert ledger.rows() == rows


@pytest.mark.parametrize("stop", ["append", "receipt", "publish"])
async def test_resumes_after_a_stop_at_the_subscriber(
    tmp_path: Path,
    subscriber: tuple[Ledger, WorkLedgerAppendHost, list[str]],
    bus: Any,
    monkeypatch: pytest.MonkeyPatch,
    stop: str,
) -> None:
    ledger, host, deliveries = subscriber
    ids = ["m1", "m2", "m3"]
    concord = Concord(tmp_path, [message(i, "hello") for i in ids])
    target = {
        "append": host.topics.writer_command_topic(ledger.writer),
        "receipt": host.topics.success,
        "publish": _RECORDED_TOPIC,
    }[stop]
    publish = bus.publish
    attempts = 0

    async def interrupt(topic: str, *args: Any, **kwargs: Any) -> Any:
        nonlocal attempts
        if topic == target:
            attempts += 1
            if attempts == 2:
                if stop == "receipt":
                    return None  # the host wrote the row but the caller times out
                raise OSError("interrupted")
        return await publish(topic, *args, **kwargs)

    monkeypatch.setattr(bus, "publish", interrupt)
    stopped = await _record(concord)
    assert stopped.status == "failed"
    assert stopped.error
    assert attempts == 2
    assert len(ledger.rows()) == (1 if stop == "append" else 2)

    resumed = await _record(concord)
    assert resumed.status == "ok", resumed.error
    assert deliveries == ids
    assert resumed.recorded == ("m2", "m3")
    assert resumed.missing == ()
    assert len(ledger.rows()) == len(ids)

    assert (await _record(concord)).status == "ok"
    assert deliveries == ids
    assert len(ledger.rows()) == len(ids)


async def test_recorded_rows_are_read_page_by_page(bus: Any) -> None:
    second = _ROW.replace("m1", "m2")
    query = _Query(_latest(_NEWEST), _lines(_ROW, next_cursor="c1"), _lines(second))

    rows = await _ledger(query, bus).recorded_rows(_OLDEST_SENT)

    assert rows == (_ROW, second)
    latest, first, next_page = query.requests
    assert (latest.query.value, latest.lanes, latest.kinds) == (
        "latest-state",
        ("concord-ledger",),
        ("STATUS",),
    )
    assert (first.lane, first.lanes, first.kinds) == ("concord-ledger", (), ("STATUS",))
    assert first.until == _NEWEST + timedelta(days=1)
    assert first.since == _OLDEST_SENT - timedelta(days=1)
    assert (first.cursor, next_page.cursor) == (None, "c1")
    assert first.lines_only


_UNREAD = {"status": "error", "error": "database not read"}


@pytest.mark.parametrize(
    "pages",
    [
        (),
        (_latest(**_UNREAD),),
        (_latest(_NEWEST),),
        (_latest(_NEWEST), _lines(_ROW, truncated=True)),
        (
            _latest(_NEWEST),
            _lines(_ROW, next_cursor="c1"),
            _lines(_ROW, next_cursor="c2"),
            _lines(_ROW),
        ),
        (_latest(_NEWEST), _lines(_ROW, **_UNREAD)),
        (_latest(_NEWEST), _lines(_ROW, error="half read")),
        (_latest(_NEWEST), _lines(_ROW, status="refused")),
    ],
    ids=[
        "no_answer",
        "latest_error",
        "no_page",
        "cut",
        "too_many_pages",
        "error",
        "error_text_only",
        "refused",
    ],
)
async def test_a_partial_ledger_read_is_an_error(
    pages: tuple[dict[str, Any], ...], bus: Any
) -> None:
    with pytest.raises(ConcordLedgerUnreadableError):
        await _ledger(_Query(*pages), bus, query_max_pages=2).recorded_rows(
            _OLDEST_SENT
        )


async def test_a_failed_terminal_is_an_error(bus: Any) -> None:
    query = _Query(_latest(_NEWEST), failed=True)

    with pytest.raises(ConcordLedgerUnreadableError):
        await _ledger(query, bus).recorded_rows(_OLDEST_SENT)

    assert len(query.requests) == 1


def _event() -> ModelConcordMessageRecorded:
    return ModelConcordMessageRecorded(
        event_id=uuid4(),
        message_id="m1",
        sender="a",
        recipient="b",
        thread="m1",
        reply_to=None,
        task_id=None,
        sent_at=datetime.now(UTC),
        text="made-up words",
        withheld_parts=0,
    )


async def test_an_event_goes_to_the_declared_topic(bus: Any) -> None:
    got: list[Any] = []

    async def take(received: Any) -> None:
        got.append(received)

    await bus.subscribe_ungrouped("onex.evt.made.up.v1", take)

    await _ledger(_Query(), bus).publish(_event())

    (received,) = got
    assert received.key == b"m1"
    assert b"made-up words" in received.value


async def test_a_bus_that_does_not_answer_is_named_without_its_words(
    bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_answer(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("made-up text the error must not carry")

    monkeypatch.setattr(bus, "publish", no_answer)
    ledger = _ledger(_Query(), bus)

    with pytest.raises(ConcordLedgerBusError) as publish_error:
        await ledger.publish(_event())
    with pytest.raises(ConcordLedgerBusError) as append_error:
        await ledger.append(
            ModelWorkLedgerAppendRequest(
                request_id=uuid4(),
                rows=_ROW,
                requested_by_lane="concord-ledger",
                requesting_host="made-up-host",
                requested_at=datetime.now(UTC),
            )
        )
    await ledger.stop()

    for error in (publish_error, append_error):
        assert "OSError" in str(error.value)
        assert "made-up text" not in str(error.value)


@pytest.mark.parametrize(
    ("given", "opened_with"), [("", None), ("/made-up/root", Path("/made-up/root"))]
)
async def test_the_bus_is_opened_with_the_workspace_root(
    given: str, opened_with: Path | None, bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[dict[str, Any]] = []

    @asynccontextmanager
    async def opener(**kwargs: Any) -> AsyncIterator[object]:
        seen.append(kwargs)
        yield bus

    monkeypatch.setattr(bus_opener, "open_lane_bus", opener)
    monkeypatch.setattr(lane_bus, "bound_lane_principal", lambda: "made-up")
    settings = load_settings().model_copy(update={"workspace_root": given})

    async with open_bus_ledger(settings):
        pass

    assert seen == [
        {"bus": "kafka", "lane": "dev", "kafka_bootstrap": None, "root": opened_with}
    ]


async def test_the_event_reaches_the_topic_the_contract_declares(
    bus: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    got: list[Any] = []

    async def take(received: Any) -> None:
        got.append(received)

    @asynccontextmanager
    async def opener(**_kwargs: Any) -> AsyncIterator[object]:
        yield bus

    monkeypatch.setattr(bus_opener, "open_lane_bus", opener)
    monkeypatch.setattr(lane_bus, "bound_lane_principal", lambda: "made-up")
    await bus.subscribe_ungrouped(
        "onex.evt.omnimarket.concord-message-recorded.v1", take
    )

    async with open_bus_ledger(load_settings()) as ledger:
        await ledger.publish(_event())

    assert [r.topic for r in got] == ["onex.evt.omnimarket.concord-message-recorded.v1"]
