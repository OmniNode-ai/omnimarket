# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection-stale alarm reads the ledger's newest row over the bus, so a pod with no ledger file reads ok or stale."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.nodes.node_lab_alarm.adapters import bus_adapters
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    BusLedgerNewest,
    BusProjectionNewest,
    work_ledger_query_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_work_ledger_projection_stale import (
    EnumWorkLedgerProjectionStaleOutcome,
    ModelWorkLedgerProjectionStaleCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm.protocols import LedgerUnreadableError
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm import (
    build_work_ledger_projection_stale_handler,
)

pytestmark = pytest.mark.unit

_NODE = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes/node_lab_alarm"
_CLOCK = datetime(2026, 11, 12, 4, 0, tzinfo=UTC)


def _terminal(payload: dict[str, Any], *, failed: bool = False) -> ModelScmTerminal:
    topics = work_ledger_query_topics()
    return ModelScmTerminal(
        receipt=ModelScmBusReceipt(
            correlation_id=uuid.uuid4(),
            command_topic=topics.command,
            command_envelope_id=uuid.uuid4(),
            terminal_topic=topics.success,
            terminal_envelope_id=None,
            terminal_partition=0,
            terminal_offset="1",
        ),
        failed=failed,
        payload=payload,
    )


def _result(newest: str | None, **extra: Any) -> dict[str, Any]:
    return {
        "correlation_id": str(uuid.uuid4()),
        "query": "rows",
        "window_since": None,
        "window_until": "2026-11-12T04:00:00Z",
        "freshness": None
        if newest is None
        else {"newest_row_ts": newest, "newest_projected_at": newest, "rows_read": 1},
        **extra,
    }


def _row(ts: str, row_type: str) -> dict[str, Any]:
    return {
        "row_id": "r1",
        "row_ts": ts,
        "row_type": row_type,
        "text": f"{ts} | {row_type} | lane=x",
        "raw_row": f"{ts} | {row_type} | lane=x",
        "source": "ledger",
    }


class _Call:
    def __init__(self, terminal: ModelScmTerminal) -> None:
        self.terminal = terminal
        self.requests: list[BaseModel] = []

    def __call__(
        self, request: BaseModel, correlation_id: uuid.UUID
    ) -> ModelScmTerminal:
        self.requests.append(request)
        return self.terminal


def test_projection_stale_bus_reader_asks_the_newest_row_of_the_declared_types() -> (
    None
):
    call = _Call(
        _terminal(
            _result(
                "2026-11-12T03:59:00Z",
                rows=[_row("2026-11-12T03:59:00Z", "STATUS")],
                matched=1,
            )
        )
    )
    reader = BusLedgerNewest(
        "example-lane",
        30,
        row_types=("CLAIM", "STATUS"),
        window_seconds=86400,
        clock=lambda: _CLOCK,
        call=call,
    )
    assert reader.newest() == (datetime(2026, 11, 12, 3, 59, tzinfo=UTC), "STATUS")
    [request] = call.requests
    body = request.model_dump(mode="json")
    assert body["query"] == "rows"
    assert body["kinds"] == ["CLAIM", "STATUS"]
    assert body["since"] == "2026-11-11T04:00:00Z"


@pytest.mark.parametrize(
    "terminal",
    [
        _terminal({"status": "failed", "error": "database down"}),
        _terminal(_result(None)),
        _terminal(_result("2026-11-12T03:59:00Z", error="database error")),
    ],
    ids=["failed-terminal", "no-row-in-window", "error-set"],
)
def test_projection_stale_bus_reader_an_unread_ledger_is_unreadable(
    terminal: ModelScmTerminal,
) -> None:
    reader = BusLedgerNewest(
        "example-lane",
        30,
        row_types=("CLAIM",),
        window_seconds=86400,
        clock=lambda: _CLOCK,
        call=_Call(terminal),
    )
    with pytest.raises(LedgerUnreadableError):
        reader.newest()


def _pod_overlay(tmp_path: Path) -> ModelLabAlarmOverlay:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    block = raw["work_ledger_projection_stale"]
    block["ledger_source"] = "bus"
    # A pod has no ledger file: the path names nothing that exists.
    block["ledger_path"] = str(tmp_path / "no-such-ledger.md")
    block["persistence"]["persist_runs"] = 1
    block["persistence"]["streak_path"] = str(tmp_path / "streaks.json")
    return ModelLabAlarmOverlay.model_validate(raw)


def _run_in_pod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, projection_newest: str
) -> EnumWorkLedgerProjectionStaleOutcome:
    def fake_call(
        self: object, request: BaseModel, correlation_id: uuid.UUID
    ) -> ModelScmTerminal:
        # The ledger read names the row types; the projection read names none.
        if request.model_dump(mode="json")["kinds"]:
            return _terminal(
                _result(
                    "2026-11-12T03:59:00Z",
                    rows=[_row("2026-11-12T03:59:00Z", "CLAIM")],
                    matched=1,
                )
            )
        return _terminal(_result(projection_newest))

    monkeypatch.setattr(bus_adapters.BusLedgerNewest, "_bus_call", fake_call)
    monkeypatch.setattr(BusProjectionNewest, "_bus_call", fake_call)
    overlay = _pod_overlay(tmp_path)
    assert overlay.work_ledger_projection_stale is not None
    handler = build_work_ledger_projection_stale_handler(
        overlay, overlay.work_ledger_projection_stale, lambda: _CLOCK
    )
    return handler.handle(
        ModelWorkLedgerProjectionStaleCommand(correlation_id="pod-1", write=False)
    ).outcome


def test_projection_stale_bus_reader_pod_with_no_ledger_file_reads_ok(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _run_in_pod(tmp_path, monkeypatch, "2026-11-12T03:58:00Z")
    assert outcome is EnumWorkLedgerProjectionStaleOutcome.OK


def test_projection_stale_bus_reader_pod_with_no_ledger_file_reads_stale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcome = _run_in_pod(tmp_path, monkeypatch, "2026-11-12T03:00:00Z")
    assert outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM
