# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read window longer than the declared maximum is refused before any row is read (OMN-26609).

The maximum is the settings store's ``max_rows_window_days`` for the node, else the contract's
``work_ledger_query.rows_max_window_days``. A read with no start is a read of the whole record.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerWindowBoundRefusal,
)
from omnimarket.nodes.node_commitment_check_runner_effect.handlers.handler_commitment_check_runner import (
    HandlerCommitmentCheckRunner,
)
from omnimarket.nodes.node_commitment_check_runner_effect.models import (
    ModelCheckExecution,
    ModelCommitmentCheckCommand,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerRowSource,
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelLedgerQuery
from omnimarket.nodes.node_red_main_alarm_effect.ports import AlarmBusPorts
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ProtocolWorkLedgerQueryReader,
)
from tests.nodes.node_commitment_check_runner_effect.support import (
    RUN_AT,
    commitment_id,
    ledger_rules,
    open_commitment_line,
    runner_rules,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    NOW,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)


class _SpyLedger:
    """An empty store that records every read asked of it."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def freshness(self, **_: object) -> tuple[None, None]:
        self.calls.append("freshness")
        return None, None

    def read_rows(self, **_: object) -> tuple[()]:
        self.calls.append("read_rows")
        return ()

    def read_parity_receipts(self, **_: object) -> tuple[()]:
        self.calls.append("read_parity_receipts")
        return ()


def _ask(ledger: _SpyLedger, **fields: object) -> ModelWorkLedgerQueryResult:
    reader = cast(ProtocolWorkLedgerQueryReader, ledger)
    handler = HandlerWorkLedgerQuery(reader=reader, now=lambda: NOW)
    request = ModelWorkLedgerQueryRequest.model_validate(
        {"correlation_id": CORRELATION, "query": EnumWorkLedgerQueryKind.ROWS, **fields}
    )
    return handler.handle(request)


def _declared_days() -> int:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return int(contract["work_ledger_query"]["rows_max_window_days"])


def _assert_refused(
    result: ModelWorkLedgerQueryResult, ledger: _SpyLedger, days: int
) -> None:
    assert result.status == "refused"
    assert result.refusal is not None
    assert result.refusal.code == "window_over_bound"
    assert isinstance(result.refusal, ModelWorkLedgerWindowBoundRefusal)
    assert result.refusal.max_window_days == days
    assert f"{days} days" in result.refusal.suggestion
    assert result.rows == ()
    assert result.lines == ()
    assert result.freshness is None
    assert ledger.calls == []


@pytest.mark.parametrize(
    "query",
    [
        EnumWorkLedgerQueryKind.ROWS,
        EnumWorkLedgerQueryKind.RULINGS,
        EnumWorkLedgerQueryKind.NEWEST_PER_LANE,
    ],
)
def test_a_window_one_second_over_the_maximum_is_refused_before_any_read(
    query: EnumWorkLedgerQueryKind,
) -> None:
    days = _declared_days()
    ledger = _SpyLedger()

    result = _ask(ledger, query=query, since=NOW - timedelta(days=days, seconds=1))

    _assert_refused(result, ledger, days)


def test_a_paged_read_of_a_longer_window_is_refused() -> None:
    days = _declared_days()
    ledger = _SpyLedger()

    result = _ask(
        ledger, since=NOW - timedelta(hours=1000), page_size=100, lines_only=True
    )

    _assert_refused(result, ledger, days)


@pytest.mark.parametrize(
    "fields",
    [
        {"full": True, "page_size": 100},
        {"query": EnumWorkLedgerQueryKind.RULINGS},
        {"query": EnumWorkLedgerQueryKind.NEWEST_PER_LANE},
        {"row_ref": "2026-09-01T00:00:00Z"},
    ],
    ids=["full-paged", "rulings", "newest-per-lane", "row-ref"],
)
def test_a_read_with_no_start_is_the_whole_record_and_is_refused(
    fields: dict[str, object],
) -> None:
    ledger = _SpyLedger()

    result = _ask(ledger, **fields)

    _assert_refused(result, ledger, _declared_days())


def test_a_window_of_exactly_the_maximum_is_read() -> None:
    ledger = _SpyLedger()

    result = _ask(ledger, since=NOW - timedelta(days=_declared_days()))

    assert result.status != "refused", result.refusal
    assert "read_rows" in ledger.calls


def test_the_longest_reader_window_hours_read_is_still_answered() -> None:
    """The reader caps window_hours at 720; its since is read a little later than it was computed."""
    ledger = _SpyLedger()

    result = _ask(ledger, since=NOW - timedelta(hours=720, minutes=10))

    assert result.status != "refused", result.refusal


def test_a_long_past_window_that_is_short_is_read() -> None:
    ledger = _SpyLedger()

    result = _ask(
        ledger,
        since=NOW - timedelta(days=200),
        until=NOW - timedelta(days=199),
    )

    assert result.status != "refused", result.refusal


def test_a_rows_read_with_no_start_keeps_the_default_window() -> None:
    ledger = _SpyLedger()

    result = _ask(ledger)

    assert result.status != "refused", result.refusal
    assert result.bounded is True


def test_the_settings_document_replaces_the_contract_maximum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "default_rows_window_days: 3\nmax_rows_window_days: 5\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_LEDGER_QUERY_OVERLAY", str(overlay))
    ledger = _SpyLedger()

    result = _ask(ledger, since=NOW - timedelta(days=6))

    _assert_refused(result, ledger, 5)


class _QueryBus:
    """The alarm's bus caller, answered by the real query handler over an in-memory ledger."""

    def __init__(self, reader: InMemoryWorkLedgerQueryReader) -> None:
        self.handler = HandlerWorkLedgerQuery(reader=reader)
        self.windows: list[timedelta] = []
        self.refused = 0

    async def call_topics(
        self, *, request: ModelWorkLedgerQueryRequest, **_: object
    ) -> SimpleNamespace:
        result = self.handler.handle(request)
        if result.status == "refused":
            self.refused += 1
        else:
            assert request.since is not None
            assert request.until is not None
            self.windows.append(request.until - request.since)
        return SimpleNamespace(
            failed=False, payload={"result": result.model_dump(mode="json")}
        )


def _alarm_ports(
    monkeypatch: pytest.MonkeyPatch, reader: InMemoryWorkLedgerQueryReader
) -> tuple[AlarmBusPorts, _QueryBus]:
    ports = AlarmBusPorts(
        None,
        cast(Any, object()),
        EventBusInmemory(environment="test", group="test"),
        cast(Any, object()),
    )
    bus = _QueryBus(reader)
    monkeypatch.setattr(ports, "_calls", bus)
    return ports, bus


def _alarm_pair(request_id: str, at: datetime) -> InMemoryWorkLedgerQueryReader:
    reader = InMemoryWorkLedgerQueryReader()
    stamp = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    for row_type in ("STATUS", "MSG"):
        reader.ingest(
            {
                "row_id": row_type,
                "row_type": row_type,
                "raw_row": f"{stamp} | {row_type} | lane=a | req={request_id} | red",
            }
        )
    return reader


async def test_the_red_main_alarm_lookup_of_an_unsent_alarm_is_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports, bus = _alarm_ports(monkeypatch, InMemoryWorkLedgerQueryReader())

    assert await ports.recorded(uuid4()) is False

    assert bus.refused == 0
    assert bus.windows == [timedelta(days=_declared_days())]


async def test_the_red_main_alarm_lookup_finds_its_sent_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = uuid4()
    at = datetime.now(UTC) - timedelta(days=2)
    ports, _ = _alarm_ports(monkeypatch, _alarm_pair(str(request_id), at))

    assert await ports.recorded(request_id, at) is True


async def test_the_red_main_alarm_lookup_finds_a_pair_older_than_the_maximum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    request_id = uuid4()
    days = _declared_days()
    at = datetime.now(UTC) - timedelta(days=days * 2 + 5)
    ports, bus = _alarm_ports(monkeypatch, _alarm_pair(str(request_id), at))

    assert await ports.recorded(request_id, at - timedelta(minutes=1)) is True

    assert bus.refused == 0
    assert bus.windows == [timedelta(days=days)] * 3


async def test_the_red_main_alarm_lookup_stops_at_the_time_the_check_turned_red(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ports, bus = _alarm_ports(monkeypatch, InMemoryWorkLedgerQueryReader())
    days = _declared_days()

    red_since = datetime.now(UTC) - timedelta(days=days + 1)
    assert await ports.recorded(uuid4(), red_since) is False

    assert len(bus.windows) == 2


async def test_the_red_main_alarm_lookup_follows_a_shorter_settings_maximum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "default_rows_window_days: 3\nmax_rows_window_days: 5\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_LEDGER_QUERY_OVERLAY", str(overlay))
    request_id = uuid4()
    at = datetime.now(UTC) - timedelta(days=8)
    ports, bus = _alarm_ports(monkeypatch, _alarm_pair(str(request_id), at))

    assert await ports.recorded(request_id, at - timedelta(minutes=1)) is True

    assert bus.refused == 1
    assert bus.windows == [timedelta(days=5)] * 2


class _ReadCommand:
    """The read command, answered by the real query handler; a refusal exits as the CLI does."""

    def __init__(self, lines: list[str], now: datetime) -> None:
        reader = InMemoryWorkLedgerQueryReader()
        for index, line in enumerate(lines):
            reader.ingest({"row_id": str(index), "raw_row": line})
        self.handler = HandlerWorkLedgerQuery(reader=reader, now=lambda: now)
        self.windows: list[timedelta] = []
        self.refused = 0

    def __call__(
        self, args: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        sent = json.loads(kwargs["input"])
        request = ModelWorkLedgerQueryRequest.model_validate(
            {"correlation_id": uuid4(), **sent}
        )
        result = self.handler.handle(request)
        if result.refusal is not None:
            self.refused += 1
            stderr = (
                "Error: Work-ledger read refused (WorkLedgerQueryError): "
                f"Ledger node refused the request: {result.refusal.suggestion}"
            )
            return subprocess.CompletedProcess(args, 1, stdout="", stderr=stderr)
        assert request.since is not None
        assert request.until is not None
        self.windows.append(request.until - request.since)
        return subprocess.CompletedProcess(
            args, 0, stdout=result.model_dump_json(), stderr=""
        )


class _PassingCheck:
    def run(self, argv: list[str], timeout_seconds: int) -> ModelCheckExecution:
        return ModelCheckExecution(exit_code=0)


def _commitment_run(
    monkeypatch: pytest.MonkeyPatch, command: _ReadCommand
) -> tuple[Any, InMemoryLedger]:
    monkeypatch.setattr(subprocess, "run", command)
    appender = InMemoryLedger()
    runner = HandlerCommitmentCheckRunner(
        rules=runner_rules(),
        commitment_rules=ledger_rules(),
        source=CommandLedgerRowSource(["read"], timeout_seconds=30, row_limit=5000),
        appender=appender,
        executor=_PassingCheck(),
        clock=lambda: RUN_AT,
    )
    return runner.handle(ModelCommitmentCheckCommand(correlation_id="run-1")), appender


def test_the_commitment_runner_read_at_its_live_lookback_is_paged_inside_the_bound(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2160 h back plus a day ahead is 91 days; every commitment in it is still checked."""
    ages = (10, 45 * 24 * 60, 89 * 24 * 60)
    command = _ReadCommand([open_commitment_line(age) for age in ages], RUN_AT)
    assert runner_rules().ledger_lookback_hours == 2160

    result, appender = _commitment_run(monkeypatch, command)

    assert result.status == "completed", result.failure
    assert {o.commitment_id for o in result.outcomes} == {
        commitment_id(age) for age in ages
    }
    assert len(appender.lines) == len(ages)
    assert command.refused == 0
    days = timedelta(days=_declared_days())
    assert command.windows == [days, days, timedelta(days=91) - 2 * days]


def test_the_command_route_follows_a_shorter_settings_maximum(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        "default_rows_window_days: 3\nmax_rows_window_days: 5\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_LEDGER_QUERY_OVERLAY", str(overlay))
    ages = (10, 20 * 24 * 60)
    command = _ReadCommand([open_commitment_line(age) for age in ages], RUN_AT)

    result, _ = _commitment_run(monkeypatch, command)

    assert result.status == "completed", result.failure
    assert len(result.outcomes) == len(ages)
    assert max(command.windows) == timedelta(days=5)


def test_a_row_on_the_cut_between_two_reads_is_returned_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    since = RUN_AT - timedelta(days=_declared_days() + 2, microseconds=-500_000)
    cut = since.replace(microsecond=0) + timedelta(days=_declared_days())
    line = f"{cut:%Y-%m-%dT%H:%M:%SZ} | STATUS | lane=a | on the cut"
    command = _ReadCommand([line], RUN_AT)
    monkeypatch.setattr(subprocess, "run", command)
    source = CommandLedgerRowSource(["read"], timeout_seconds=30, row_limit=50)

    read = source.read(ModelLedgerQuery(since=since, until=RUN_AT, row_type="STATUS"))

    assert read.error is None
    assert [row.raw for row in read.rows] == [line]
    assert len(command.windows) == 2
