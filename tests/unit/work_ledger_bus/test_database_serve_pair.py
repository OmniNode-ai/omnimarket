# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two hosts serve one ledger from the database, one at a time, and either takes over from the other (OMN-19609).

The serve ran on the operator's workstation alone, so no host could append while that one was loaded, asleep or off.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.handlers.node_overlay_reader import OVERLAY_ROOTS_ENV
from omnimarket.handlers.work_ledger_consume.consume_watch import readiness_probe
from omnimarket.models.work_ledger_append import EnumLedgerAppendMode, ModelBusAppend
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendRequest,
    runtime_work_ledger_serve,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
    database_flip,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    LEDGER_NAME,
    PostgresLedgerStore,
    ServeModeFollower,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    database_serve_handler,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreUnavailableError,
)
from omnimarket.work_ledger_bus.cli import work_ledger_group

pytestmark = pytest.mark.unit

WRITER = "developer"


class _SlowTable(InMemoryBusLedgerStore):
    """A table whose reads take long enough that two unlocked steps would both read before either writes."""

    def holds_cell(self, cell: str) -> bool:
        held = super().holds_cell(cell)
        time.sleep(0.05)
        return held

    def lookup(self, request_id: UUID) -> ModelBusAppend | None:
        held = super().lookup(request_id)
        time.sleep(0.02)
        return held


class _Sink:
    def __init__(self, *, dies: bool = False) -> None:
        self.landed: list[ModelBusAppend] = []
        self.dies = dies

    def accepted(self, landed: ModelBusAppend) -> None:
        if self.dies:
            raise SystemExit("the host died before it handed the rows on")
        self.landed.append(landed)


def _host(
    name: str, table: InMemoryBusLedgerStore, sink: _Sink | None = None
) -> HandlerWorkLedgerAppendEffect:
    serve = database_serve_handler(name, (WRITER,), "operator")
    serve.bind_bus(table, InMemoryBusLedgerJudge(), sink)
    return serve


def _request(row_id: str | None = None) -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    cell = f" | id={row_id}" if row_id else ""
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-12-14T12:00:00Z | STATUS | lane=probe | ticket=OMN-19609{cell} | req={request_id} | probe",
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
        append_if_absent_row_id=row_id,
    )


def _together(*calls: Callable[[], Any]) -> list[Any]:
    start = threading.Barrier(len(calls))

    def run(call: Callable[[], Any]) -> Any:
        start.wait()
        return call()

    with ThreadPoolExecutor(len(calls)) as pool:
        return [done.result() for done in [pool.submit(run, call) for call in calls]]


def test_one_command_on_both_hosts_lands_once() -> None:
    """A rebalance can hand a command to the second host while the first is still appending it."""
    table = _SlowTable()
    first, second = _host("a", table), _host("b", table)
    for _ in range(10):
        request = _request()
        answers = _together(
            lambda r=request: first.handle(r, writer_principal=WRITER),
            lambda r=request: second.handle(r, writer_principal=WRITER),
        )
        assert sorted(a.status for a in answers) == ["accepted", "duplicate"]
        assert answers[0].ledger_seq == answers[1].ledger_seq
    assert table.head == 10


def test_the_check_and_the_append_of_two_hosts_never_overlap() -> None:
    """Two commands that each check for the same row id: on two hosts, one of them must see the other's row."""
    table = _SlowTable()
    first, second = _host("a", table), _host("b", table)
    answers = _together(
        lambda: first.handle(
            _request("2026-12-14T12:00:00Z-x"), writer_principal=WRITER
        ),
        lambda: second.handle(
            _request("2026-12-14T12:00:00Z-x"), writer_principal=WRITER
        ),
    )
    assert sorted(a.status for a in answers) == ["accepted", "already-present"]
    assert table.head == 1


def test_a_host_that_died_after_the_commit_leaves_its_row_events_to_the_other() -> None:
    table, sink = InMemoryBusLedgerStore(), _Sink()
    request = _request()
    with pytest.raises(SystemExit):
        _host("a", table, _Sink(dies=True)).handle(request, writer_principal=WRITER)

    answer = _host("b", table, sink).handle(request, writer_principal=WRITER)

    assert answer.status is EnumWorkLedgerAppendStatus.DUPLICATE
    assert table.head == 1
    assert [landed.request_id for landed in sink.landed] == [request.request_id]


class _Follower(ServeModeFollower):
    def __init__(self, table: InMemoryBusLedgerStore, handler: Any, root: Path) -> None:
        super().__init__(
            handler,
            ledger_name=LEDGER_NAME,
            database_only=True,
            environ={OVERLAY_ROOTS_ENV: str(root)},
        )
        self.table, self.up = table, False

    def _bind(self, window_hours: int) -> Any:
        if not self.up:
            raise LedgerStoreUnavailableError("ConnectionRefusedError")
        self._handler.bind_bus(self.table, InMemoryBusLedgerJudge(), None)


def test_a_serve_with_no_file_waits_for_the_database_and_never_goes_to_a_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    overlay = tmp_path / "work_ledger_serve_mode" / "overlay.yaml"
    overlay.parent.mkdir()
    overlay.write_text("schema_version: 1\nappend_mode: file\n")
    serve = database_serve_handler("a", (WRITER,), "operator")
    follower = _Follower(InMemoryBusLedgerStore(), serve, tmp_path)

    assert follower.hold_if_exported()
    follower.apply_once()
    assert (
        serve.handle(_request(), writer_principal=WRITER).status
        is EnumWorkLedgerAppendStatus.RETRY
    )

    follower.up = True
    assert follower.apply_once() == "resumed on the database"
    assert follower.apply_once() == ""
    assert serve.mode is EnumLedgerAppendMode.BUS
    assert (
        serve.handle(_request(), writer_principal=WRITER).status
        is EnumWorkLedgerAppendStatus.ACCEPTED
    )


def test_a_serve_with_no_file_judges_under_the_name_the_guards_govern() -> None:
    assert grammar.governs(LEDGER_NAME)
    judge = database_flip.ReducerBusJudge(
        SimpleNamespace(window_text=str), ledger_name=LEDGER_NAME
    )
    refusal = judge.refusal(
        "2026-12-14T12:00:00Z | NOTE | lane=x | ticket=OMN-1 | not a row type"
    )
    assert "row grammar" in (refusal or "")


# --- the Postgres store's held step ------------------------------------------------------------------


class _Transaction:
    def __init__(self, conn: _Connection) -> None:
        self.conn = conn

    async def start(self) -> None:
        self.conn.log.append("begin")

    async def commit(self) -> None:
        self.conn.log.append("commit")


class _Connection:
    def __init__(self, *, lost: bool = False) -> None:
        self.log: list[str] = []
        self.lost = lost

    def transaction(self) -> _Transaction:
        return _Transaction(self)

    async def execute(self, sql: str, *args: object) -> None:
        self.log.append(f"{sql} {args}")

    async def fetchval(self, sql: str, *args: object) -> int:
        if self.lost:
            raise ConnectionResetError("the host lost its connection")
        return 41

    async def close(self, timeout: float | None = None) -> None:
        self.log.append("close")


def _store(conns: list[_Connection]) -> PostgresLedgerStore:
    async def connect(dsn: str) -> _Connection:
        return conns.pop(0)

    return PostgresLedgerStore(
        "dsn", latest_row_types=frozenset(), window_hours=24, connect=connect
    )


ROW = "2026-12-14T12:00:00Z | STATUS | lane=probe | ticket=OMN-19609 | probe"


def test_the_rows_land_on_the_connection_that_holds_the_ledger(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    written: list[Any] = []

    async def persist(conn: Any, *args: Any, **kwargs: Any) -> int:
        written.append(conn)
        return 1

    monkeypatch.setattr(database_flip, "persist_folded_row", persist)
    held = _Connection()
    store = _store([held])
    with store.exclusive():
        landed = store.append(uuid4(), 1, ROW)
        # Committed, so the next host may go on while this one publishes its answer.
        assert held.log[-1] == "commit"

    assert landed.ledger_seqs == (42,)
    assert written == [held]
    assert "work-ledger-serve:rolling-work-ledger" in " ".join(held.log)
    assert any("idle_in_transaction_session_timeout" in line for line in held.log)
    # OMN-28167: the transaction and its lock end with the step; the connection stays for the next one.
    assert held.log[-1] == "commit"


def test_a_holder_that_lost_its_connection_lands_nothing_and_is_asked_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = _Connection(lost=True)
    store = _store([held])
    with pytest.raises(LedgerStoreUnavailableError), store.exclusive():
        store.append(uuid4(), 1, ROW)
    assert "commit" not in held.log


# --- the group the two hosts share ---------------------------------------------------------------------


class _Bus:
    def __init__(self) -> None:
        self.assignments: dict[str, list[int]] = {"t1": [0], "t2": [0]}
        self.alive = {"t1": True, "t2": True}
        self.stalled: dict[str, float] = {}

    async def get_readiness_status(self) -> SimpleNamespace:
        return SimpleNamespace(
            assignments=self.assignments, consume_tasks_alive=self.alive
        )

    def consumer_sync_statuses(self) -> tuple[SimpleNamespace, ...]:
        return tuple(
            SimpleNamespace(
                topic=topic,
                stalled_seconds=self.stalled.get(topic, 0.0),
                last_rejoin_failed=False,
            )
            for topic in self.alive
        )


@pytest.mark.asyncio
async def test_a_topic_the_other_host_holds_is_not_retaken() -> None:
    bus = _Bus()
    shared = readiness_probe(bus, lambda: ("t1", "t2"), shared_groups=True)
    alone = readiness_probe(bus, lambda: ("t1", "t2"))
    assert await shared() == ""
    assert await alone() == ""

    bus.assignments = {"t1": [0], "t2": []}
    assert await shared() == ""
    assert "lost assignment" in await alone()

    bus.assignments = {"t1": [], "t2": []}
    assert await shared() == ""


@pytest.mark.asyncio
async def test_a_topic_nobody_drains_is_still_retaken() -> None:
    bus = _Bus()
    probe = readiness_probe(bus, lambda: ("t1", "t2"), shared_groups=True)
    assert await probe() == ""
    bus.assignments = {"t1": [0], "t2": []}
    bus.stalled = {"t2": 30.0}
    assert "t2" in await probe()
    bus.stalled, bus.alive = {}, {"t1": True, "t2": False}
    assert "t2" in await probe()


# --- the commands and the units -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--database-only", "--ledger", "x.md"], "takes neither"),
        (["--ledger", "x.md"], "--append-command"),
        ([], "--database-only"),
        (["--database-only", "--operator-capture"], "--operator-principal"),
    ],
)
def test_serve_refuses_a_command_that_is_half_file_and_half_database(
    args: list[str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_WORK_LEDGER_OPERATOR_PRINCIPAL", raising=False)
    result = CliRunner().invoke(
        work_ledger_group,
        ["serve", "--host-name", "a", "--writer-principal", "w", *args],
    )
    assert result.exit_code == 2
    assert message in result.output


def _writers_overlay(root: Path, **more: object) -> Path:
    path = root / "node_work_ledger_append_effect" / "overlay.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {
        "schema_version": "service_writers.v1",
        "writers": [{"principal": "example-service-login", "why": "a service"}],
        **more,
    }
    path.write_text(yaml.safe_dump(document))
    return root


def test_a_lab_host_serves_from_its_contract_its_overlay_and_its_name(
    tmp_path: Path,
) -> None:
    root = _writers_overlay(tmp_path, operator_principal="example-operator")
    argv = runtime_work_ledger_serve.serve_argv(
        {OVERLAY_ROOTS_ENV: str(root), "ONEX_LEDGER_HOST_NAME": "a-host"}
    )
    assert argv[:2] == ["serve", "--database-only"]
    assert argv[argv.index("--host-name") + 1] == "a-host"
    assert argv[argv.index("--operator-principal") + 1] == "example-operator"


@pytest.mark.parametrize(
    ("host", "more", "message"),
    [
        ("", {"operator_principal": "example-operator"}, "ONEX_LEDGER_HOST_NAME"),
        ("a-host", {}, "operator_principal is absent"),
        ("a-host", {"operator_principal": "not a login"}, "does not match"),
    ],
)
def test_a_lab_host_with_an_input_missing_does_not_start(
    tmp_path: Path, host: str, more: dict[str, object], message: str
) -> None:
    root = _writers_overlay(tmp_path, **more)
    with pytest.raises(ValueError, match=message):
        runtime_work_ledger_serve.serve_argv(
            {OVERLAY_ROOTS_ENV: str(root), "ONEX_LEDGER_HOST_NAME": host}
        )


def test_the_install_check_runs_the_probe_without_the_store_reader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The unit starts through the host store reader and the installer's check does not."""
    root = _writers_overlay(tmp_path, operator_principal="example-operator")
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(root))
    monkeypatch.setenv("ONEX_LEDGER_HOST_NAME", "a-host")
    monkeypatch.delenv(database_flip.DB_URL_ENV, raising=False)
    monkeypatch.delenv(database_flip.DB_ENV_FILE_ENV, raising=False)
    assert runtime_work_ledger_serve.main(["--probe"]) == 0
    assert '"database": "read at start"' in capsys.readouterr().out
    monkeypatch.delenv("ONEX_LEDGER_HOST_NAME")
    assert runtime_work_ledger_serve.main(["--probe"]) == 78
