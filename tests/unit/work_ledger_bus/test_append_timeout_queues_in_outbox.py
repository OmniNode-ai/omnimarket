# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A consumer timeout queues a valid append in the outbox instead of refusing it (OMN-27479, plan task RC.1).

The binding reads healthy and the consumer does not answer: the writer's CLAIM must not be refused.
The row is judged first (grammar, admission) so an invalid row is never queued, then kept in the
existing outbox under its request id, and a direct replay lands it once however often it is delivered.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from click.testing import CliRunner
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.handlers.bus_binding import outbox
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)
from omnimarket.work_ledger_bus import cli

pytestmark = pytest.mark.unit

PENDING_LISTING_DEADLINE_SECONDS = 5.0


@pytest.fixture(autouse=True)
def timed_out_consumer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ONEX_WORK_LEDGER_WRITER_PRINCIPALS", "operator")
    monkeypatch.setenv("ONEX_WORK_LEDGER_OPERATOR_PRINCIPAL", "operator")

    @contextlib.asynccontextmanager
    async def open_bus(**_: object) -> AsyncIterator[ProtocolLabRunBus]:
        yield EventBusInmemory(environment="local", group="timeout-test")

    class Caller:
        def __init__(self, bus: ProtocolLabRunBus, *, principal: str) -> None:
            pass

        async def append(
            self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
        ) -> ModelWorkLedgerAppendReceipt:
            raise TimeoutError

        async def stop(self) -> None:
            pass

    monkeypatch.setattr(cli, "open_lab_run_bus", open_bus)
    monkeypatch.setattr(cli, "bound_lane_principal", lambda: "lane-principal")
    monkeypatch.setattr(cli, "WorkLedgerAppendCaller", Caller)


def _append(tmp_path: Path, request_id: object, rows: str) -> tuple[int, str]:
    result = CliRunner().invoke(
        cli.work_ledger_group,
        [
            "append",
            "--bus-lane",
            "declared",
            "--lane",
            "writer",
            "--host",
            "lab-host",
            "--request-id",
            str(request_id),
            "--omnibase-path",
            str(tmp_path),
            "--kafka-bootstrap",
            "broker",
        ],
        input=rows,
    )
    return result.exit_code, result.stdout


def _claim(request_id: object) -> str:
    return (
        "2026-12-12T18:00:00Z | STATUS | lane=writer | "
        f"req={request_id} | still working\n"
    )


def _state(tmp_path: Path) -> Path:
    return tmp_path / "state"


def _handler(ledger: Path) -> HandlerWorkLedgerAppendEffect:
    return HandlerWorkLedgerAppendEffect(
        LocalLedgerAppendCommand(
            [
                sys.executable,
                "-c",
                "import sys; from pathlib import Path; "
                "p = Path(sys.argv[1]); "
                "p.write_text(p.read_text() + sys.argv[3] + '\\n')",
                str(ledger),
            ]
        ),
        LocalLedgerFile(ledger),
        "test-ledger-host",
        writer_principals=["operator"],
        operator_principal="operator",
    )


def test_consumer_timeout_queues_in_outbox(tmp_path: Path) -> None:
    request_id = uuid4()
    started = time.monotonic()
    code, stdout = _append(tmp_path, request_id, _claim(request_id))
    assert code == 0, stdout
    receipt = json.loads(stdout)
    assert receipt["status"] == "queued"
    assert receipt["request_id"] == str(request_id)
    listed = outbox.pending(_state(tmp_path))
    assert time.monotonic() - started < PENDING_LISTING_DEADLINE_SECONDS
    assert len(listed) == 1
    entry = listed[0]
    assert entry.request_id == request_id
    assert entry.rows == _claim(request_id)
    assert abs((datetime.now(UTC) - entry.queued_at).total_seconds()) < 60


def test_invalid_row_not_queued(tmp_path: Path) -> None:
    request_id = uuid4()
    for rows in (
        f"not a ledger row req={request_id}\n",
        f"2026-12-12T18:00:00Z | NOTE | req={request_id} | legacy type\n",
        "",
    ):
        code, _ = _append(tmp_path, request_id, rows)
        assert code != 0
        assert code != 75
    assert outbox.pending(_state(tmp_path)) == []


def test_direct_replay_drains_outbox(tmp_path: Path) -> None:
    request_id = uuid4()
    code, _ = _append(tmp_path, request_id, _claim(request_id))
    assert code == 0
    ledger = tmp_path / "ledger.md"
    ledger.write_text("# Ledger\n")
    handler = _handler(ledger)

    async def send(
        request: ModelWorkLedgerAppendRequest,
    ) -> ModelWorkLedgerAppendReceipt:
        return handler.handle(request, writer_principal="operator")

    result = asyncio.run(outbox.drain(_state(tmp_path), send))
    assert (result.replayed, result.remaining) == (1, 0)
    assert outbox.pending(_state(tmp_path)) == []
    assert ledger.read_text().count(f"req={request_id}") == 1


def test_replay_is_exactly_once(tmp_path: Path) -> None:
    request_id = uuid4()
    code, _ = _append(tmp_path, request_id, _claim(request_id))
    assert code == 0
    ledger = tmp_path / "ledger.md"
    ledger.write_text("# Ledger\n")
    handler = _handler(ledger)
    request = outbox.pending(_state(tmp_path))[0].request
    # The consumer did land the first delivery after all, then the outbox delivers it again.
    first = handler.handle(request, writer_principal="operator")
    assert first.status is EnumWorkLedgerAppendStatus.ACCEPTED

    async def send(req: ModelWorkLedgerAppendRequest) -> ModelWorkLedgerAppendReceipt:
        return handler.handle(req, writer_principal="operator")

    result = asyncio.run(outbox.drain(_state(tmp_path), send))
    assert (result.duplicates, result.remaining) == (1, 0)
    outbox.queue_request(_state(tmp_path), request)
    again = asyncio.run(outbox.drain(_state(tmp_path), send))
    assert again.duplicates == 1
    assert ledger.read_text().count(f"req={request_id}") == 1
