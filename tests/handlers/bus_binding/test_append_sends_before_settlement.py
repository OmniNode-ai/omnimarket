# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ledger append publishes its own row before any refusal settlement or ledger read runs (OMN-21959).

One guard-refusal case left open made every send read 168 hours of one lane's rows first: a send measured
97.7 s, and sends cut off by their caller's 120 s limit never published. These tests run the real ``append``
command over the in-memory bus standing in for a healthy durable one, with the ledger reader replaced by a
stub process that blocks.
"""

from __future__ import annotations

import json
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.handlers.bus_binding import outbox, recovery
from omnimarket.handlers.bus_binding.guard_port_types import GuardPorts
from omnimarket.handlers.bus_binding.guard_ports import LANE_ROWS_WINDOW_HOURS
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_exception_queue_effect.container.container_exception_queue_effect import (
    create_handler_exception_emit,
    create_handler_exception_queue,
)
from omnimarket.nodes.node_exception_queue_effect.models import (
    ModelExceptionEmitRequest,
    ModelExceptionQueueRequest,
    ModelExceptionRow,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderStatus,
)
from omnimarket.work_ledger_bus import cli as bus_cli
from tests.unit.bus_binding.test_bus_binding_fallback import LANE, _Switch
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_filters_ledger_cut5 import (
    SEAM_NOW,
    QueryNodePointRead,
    reader,
    rows_request,
)

pytestmark = pytest.mark.unit

WRITER = "lane-with-an-open-case"
ROWS = "2026-12-22T09:00:00Z | STATUS | lane=sender | ticket=OMN-21959 | the row this command sends"
FRICTION_REFUSAL = (
    "ledger_lock: OMN-18274 friction guard rejected append: TERMINAL row asserts friction "
    "but no FRICTION row for the lane exists"
)


class _Caller:
    """The bus caller: it accepts the command's own row, refuses any queued one, and notes what had run by then."""

    sent: list[tuple[uuid.UUID, bool]] = []
    read_marker: Path
    refuse: frozenset[uuid.UUID] = frozenset()

    def __init__(self, bus: object, *, principal: str) -> None:
        del bus, principal

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt:
        del timeout_s
        self.sent.append((request.request_id, self.read_marker.exists()))
        refused = request.request_id in self.refuse
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.REFUSED
            if refused
            else EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=65 if refused else 0,
            message=FRICTION_REFUSAL if refused else "appended",
            ledger_lines=[] if refused else [1],
            ledger_host="h200",
            duration_ms=1,
        )

    async def stop(self) -> None:
        return None


@pytest.fixture
def state(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, Path]:
    """The append command wired to a healthy durable binding; returns (state dir, the stub reader's marker)."""
    del workspace
    directory = tmp_path / "state"
    marker = tmp_path / "reader-started"
    switch = _Switch()
    switch.up = True
    monkeypatch.setattr(bus_cli, "open_lab_run_bus", switch)
    monkeypatch.setattr(bus_cli, "bound_lane_principal", lambda: "principal")
    monkeypatch.setattr(bus_cli, "WorkLedgerAppendCaller", _Caller)
    monkeypatch.setattr(_Caller, "sent", [])
    monkeypatch.setattr(_Caller, "read_marker", marker, raising=False)
    monkeypatch.setattr(_Caller, "refuse", frozenset())
    monkeypatch.setenv("ONEX_STATE_DIR", str(directory))
    return directory, marker


def _blocking_reader(
    tmp_path: Path, marker: Path, monkeypatch: pytest.MonkeyPatch, seconds: int
) -> None:
    """A ledger reader interpreter that notes each start and then does not answer for ``seconds``."""
    stub = tmp_path / "blocking-reader"
    stub.write_text(
        f"#!/bin/sh\necho started >> '{marker}'\nexec sleep {seconds}\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    monkeypatch.setenv("ONEX_LEDGER_READER_PYTHON", str(stub))


def _open_case(state_dir: Path, lane: str = WRITER) -> None:
    create_handler_exception_emit().handle(
        ModelExceptionEmitRequest(
            state_dir=state_dir / "exception-queue",
            row=ModelExceptionRow(
                cls=recovery.REFUSED_CLASS,
                key=f"lane={lane} request={uuid.uuid4()}",
                source=recovery.SOURCE,
                evidence=FRICTION_REFUSAL,
                tried="replayed the outbox",
                proposed_fix="correct the row and append it again",
                decision=False,
            ),
            now="2026-12-19T10:00:00Z",
        )
    )


def _open_cases(state_dir: Path) -> list[dict[str, object]]:
    rows = (
        create_handler_exception_queue()
        .handle(
            ModelExceptionQueueRequest(state_dir / "exception-queue", "orchestrator")
        )
        .rows
    )
    return [r for r in rows if r["cls"] == recovery.REFUSED_CLASS]


def _queue_row_the_ledger_will_refuse(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> uuid.UUID:
    queued = ModelWorkLedgerAppendRequest(
        request_id=uuid.uuid4(),
        rows="2026-12-22T08:00:00Z | TERMINAL | lane=queued-writer | friction=slow",
        requested_by_lane="queued-writer",
        requesting_host="h200",
        requested_at=datetime.fromisoformat("2026-12-22T08:00:00+00:00"),
    )
    outbox.queue_request(state_dir, queued)
    monkeypatch.setattr(_Caller, "refuse", frozenset({queued.request_id}))
    return queued.request_id


def _append(workspace: Path, request_id: uuid.UUID) -> Result:
    return CliRunner().invoke(
        bus_cli.work_ledger_group,
        [
            "append",
            "--bus-lane",
            LANE,
            "--omnibase-path",
            str(workspace),
            "--lane",
            "sender",
            "--host",
            "h200",
            "--request-id",
            str(request_id),
        ],
        input=ROWS,
    )


def _receipt(result: Result) -> ModelWorkLedgerAppendReceipt:
    (line,) = result.stdout.splitlines()
    return ModelWorkLedgerAppendReceipt.model_validate(json.loads(line))


def test_append_sends_before_settlement_reads_a_blocking_reader(
    tmp_path: Path,
    workspace: Path,
    state: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory, marker = state
    _blocking_reader(tmp_path, marker, monkeypatch, seconds=8)
    _open_case(directory)
    request_id = uuid.uuid4()

    result = _append(workspace, request_id)

    assert result.exit_code == 0, result.output
    assert _receipt(result).status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert _Caller.sent == [(request_id, False)], "a ledger read ran before the send"
    assert marker.exists(), "the settlement read did not run at all"


def test_append_sends_before_settlement_and_bounds_the_whole_settlement(
    tmp_path: Path,
    workspace: Path,
    state: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory, marker = state
    monkeypatch.setattr(
        recovery, "settlement_read_budget_seconds", lambda: 1.0, raising=False
    )
    _blocking_reader(tmp_path, marker, monkeypatch, seconds=20)
    for lane in ("open-a", "open-b", "open-c"):
        _open_case(directory, lane)
    queued = _queue_row_the_ledger_will_refuse(directory, monkeypatch)

    started = time.monotonic()
    result = _append(workspace, uuid.uuid4())
    elapsed = time.monotonic() - started

    assert result.exit_code == 0, result.output
    assert elapsed < 10, f"the settlement held the command {elapsed:.1f} s"
    # One budget for every read of the pass, not one per open case.
    assert marker.read_text(encoding="utf-8").splitlines() == ["started"]
    # Nothing is lost: the open cases stay, and the refusal this send found is reported.
    keys = [str(r["key"]) for r in _open_cases(directory)]
    assert len(keys) == 4
    assert f"lane=queued-writer request={queued}" in keys


class _Killed(BaseException):
    """The process going away in the middle of a settlement read."""


def _ports_that_raise(error: BaseException) -> object:
    def _lane_rows(lane: str) -> list[str]:
        del lane
        raise error

    def _factory(state_dir: Path) -> GuardPorts:
        del state_dir
        return GuardPorts(
            lane_rows=_lane_rows,
            refused_rows=lambda _: None,
            path_exists=lambda _: True,
            append=lambda _: False,
        )

    return _factory


@pytest.mark.parametrize("error", [_Killed(), RuntimeError("settlement broke")])
def test_append_sends_before_settlement_so_a_broken_settlement_loses_nothing(
    workspace: Path,
    state: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
    caplog: pytest.LogCaptureFixture,
) -> None:
    directory, _ = state
    queued = _queue_row_the_ledger_will_refuse(directory, monkeypatch)
    with monkeypatch.context() as broken:
        broken.setattr(bus_cli, "local_guard_ports", _ports_that_raise(error))
        request_id = uuid.uuid4()
        if isinstance(error, _Killed):
            with pytest.raises(_Killed):
                _append(workspace, request_id)
        else:
            # The row is published, so a failing settlement must not turn the answer into a failure: the
            # caller would send the row a second time under a new request id.
            result = _append(workspace, request_id)
            assert result.exit_code == 0, result.output
            assert _receipt(result).request_id == request_id
            assert "settlement failed" in caplog.text
    assert [sent for sent, _ in _Caller.sent] == [queued, request_id]
    assert _open_cases(directory) == []

    monkeypatch.setattr(
        bus_cli,
        "local_guard_ports",
        lambda _state_dir: GuardPorts(
            lane_rows=lambda _: [],
            refused_rows=lambda _: None,
            path_exists=lambda _: True,
            append=lambda _: False,
        ),
    )
    assert _append(workspace, uuid.uuid4()).exit_code == 0
    # The next command reports the refusal the broken pass never got to.
    assert [str(r["key"]) for r in _open_cases(directory)] == [
        f"lane=queued-writer request={queued}"
    ]


class _BoundedStore(InMemoryWorkLedgerQueryReader):
    """The in-memory rows store with the count the query node bounds a whole-window read by."""

    def read_newest_rows_matching(
        self,
        *,
        since: datetime | None,
        until: datetime,
        limit: int,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None = None,
    ) -> tuple[object, ...]:
        rows = self.read_rows_matching(
            since=since,
            until=until,
            kinds=kinds,
            contains=contains[0] if contains else None,
            term=term,
        )
        return rows[-limit:]

    def count_rows_up_to(
        self,
        *,
        since: datetime | None,
        until: datetime,
        kinds: tuple[str, ...],
        contains: tuple[str, ...],
        term: str | None,
        stop: int,
    ) -> int:
        rows = self.read_rows_matching(
            since=since,
            until=until,
            kinds=kinds,
            contains=contains[0] if contains else None,
            term=term,
        )
        return min(stop, len(rows))


def test_append_sends_before_settlement_and_its_lane_read_fits_the_query_node_bound(
    tmp_path: Path,
) -> None:
    """The lane-rows read of the settlement is narrowed in the store, so other lanes' rows are never counted."""
    contract = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
    )
    bounded = tmp_path / "contract.yaml"
    text = contract.read_text(encoding="utf-8")
    assert "rows_read_bound: 50000" in text
    bounded.write_text(
        text.replace("rows_read_bound: 50000", "rows_read_bound: 5"), encoding="utf-8"
    )
    store = _BoundedStore(now=lambda: SEAM_NOW)
    mine: list[str] = []
    for number in range(20):
        lane = WRITER if number in (3, 11) else f"other-{number}"
        stamp = (SEAM_NOW - timedelta(hours=30 - number)).strftime("%Y-%m-%dT%H:%M:%SZ")
        raw = f"{stamp} | STATUS | lane={lane} | n={number}"
        assert store.ingest({"row_id": f"row-{number:02d}", "raw_row": raw})
        if lane == WRITER:
            mine.append(raw)
    read = QueryNodePointRead(
        HandlerWorkLedgerQuery(
            reader=store, now=lambda: SEAM_NOW, contract_path=bounded
        )
    )

    answer = reader(read, clock=SEAM_NOW).handle(
        rows_request(window_hours=LANE_ROWS_WINDOW_HOURS, lanes=(WRITER,))
    )

    assert answer.status is EnumReaderStatus.OK, answer.reason
    assert list(answer.lines) == mine
