# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The projection-stale alarm asks the live source over the bus, so any host with no ledger file reads ok, stale or unread."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    BusProjectionNewest,
    work_ledger_query_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_work_ledger_projection_stale import (
    EnumWorkLedgerProjectionStaleOutcome,
    ModelWorkLedgerProjectionStaleCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelLabAlarmOverlay
from omnimarket.nodes.node_lab_alarm.protocols import ProjectionUnreadableError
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


class _Call:
    def __init__(self, terminal: ModelScmTerminal) -> None:
        self.terminal = terminal
        self.requests: list[BaseModel] = []

    def __call__(
        self, request: BaseModel, correlation_id: uuid.UUID
    ) -> ModelScmTerminal:
        self.requests.append(request)
        return self.terminal


def test_the_source_reader_asks_from_the_window_start() -> None:
    call = _Call(_terminal(_result("2026-11-12T03:59:00Z")))
    reader = BusProjectionNewest("example-lane", 30, call=call)
    since = datetime(2026, 11, 11, 4, 0, tzinfo=UTC)
    assert reader.newest(since) == datetime(2026, 11, 12, 3, 59, tzinfo=UTC)
    [request] = call.requests
    body = request.model_dump(mode="json")
    assert body["query"] == "rows"
    assert body["since"] == "2026-11-11T04:00:00Z"


@pytest.mark.parametrize(
    "terminal",
    [
        _terminal({"status": "failed", "error": "database down"}),
        _terminal(_result("2026-11-12T03:59:00Z", error="database error")),
    ],
    ids=["failed-terminal", "error-set"],
)
def test_a_refused_read_is_unreadable(terminal: ModelScmTerminal) -> None:
    reader = BusProjectionNewest("example-lane", 30, call=_Call(terminal))
    with pytest.raises(ProjectionUnreadableError):
        reader.newest(_CLOCK)


def _pod_overlay(tmp_path: Path) -> ModelLabAlarmOverlay:
    raw = yaml.safe_load((_NODE / "overlay.example.yaml").read_text(encoding="utf-8"))
    raw["bus"]["backend"] = "runtime"
    block = raw["work_ledger_projection_stale"]
    block["persistence"]["persist_runs"] = 1
    block["persistence"]["streak_path"] = str(tmp_path / "streaks.json")
    return ModelLabAlarmOverlay.model_validate(raw)


def _run_in_pod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, terminal: ModelScmTerminal
) -> EnumWorkLedgerProjectionStaleOutcome:
    def fake_call(
        self: object, request: BaseModel, correlation_id: uuid.UUID
    ) -> ModelScmTerminal:
        return terminal

    monkeypatch.setattr(BusProjectionNewest, "_bus_call", fake_call)
    overlay = _pod_overlay(tmp_path)
    assert overlay.work_ledger_projection_stale is not None
    handler = build_work_ledger_projection_stale_handler(
        overlay, overlay.work_ledger_projection_stale, lambda: _CLOCK
    )
    return handler.handle(
        ModelWorkLedgerProjectionStaleCommand(correlation_id="pod-1", write=False)
    ).outcome


@pytest.mark.parametrize(
    ("terminal", "expected"),
    [
        (
            _terminal(_result("2026-11-12T03:58:00Z")),
            EnumWorkLedgerProjectionStaleOutcome.OK,
        ),
        (
            _terminal(_result("2026-11-12T03:00:00Z")),
            EnumWorkLedgerProjectionStaleOutcome.ALARM,
        ),
        (
            _terminal({"status": "failed", "error": "database down"}),
            EnumWorkLedgerProjectionStaleOutcome.ALARM,
        ),
    ],
    ids=["fresh", "stale", "unreadable"],
)
def test_a_pod_with_no_ledger_file_reads_the_live_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    terminal: ModelScmTerminal,
    expected: EnumWorkLedgerProjectionStaleOutcome,
) -> None:
    assert _run_in_pod(tmp_path, monkeypatch, terminal) is expected
