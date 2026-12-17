# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner escalation addresses a live lane and counts a key per addressee (OMN-27744)."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta
from typing import Any

import pytest

from omnimarket.models.model_reading import ModelReadingWindowCommand
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    reason_token,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.nodes.node_reading_writer_effect.handlers.handler_reading_writer import (
    HandlerReadingWriter,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import ModelReadingOverlay
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelAppendOutcome
from tests.nodes.node_reading_writer_effect.reading_support import (
    RUN_AT,
    START,
    overlay_document,
    stamp,
)

pytestmark = pytest.mark.unit

HOUR = timedelta(hours=1)
LIVE = "orchestrator-31d9-swarm"
STALE_6 = "stale-source:parity:no-row-in-129600s"


def _hourly_run(ledger: InMemoryLedger, hour: int) -> Any:
    now = RUN_AT + hour * HOUR
    writer = HandlerReadingWriter(
        overlay=ModelReadingOverlay.model_validate(overlay_document()),
        source=ledger,
        appender=ledger,
        clock=lambda: now,
        pause=lambda _seconds: None,
    )
    result = writer.handle(
        ModelReadingWindowCommand(
            correlation_id=f"c-{hour}",
            window_start=START + hour * HOUR,
            pieces=(),
            write=True,
        )
    )
    assert result.status == "completed"
    return result


def _msgs(ledger: InMemoryLedger) -> list[str]:
    return [line for line in ledger.lines if " | MSG | " in line]


def _seeded_reading(
    piece: int,
    hours_before: int,
    *,
    verdict: str = "NOT_WORKING",
    reason: str,
    drill: bool = False,
) -> str:
    """A reading row an earlier hourly run wrote, by the cells the replay check and the escalation read."""
    window_start: datetime = START + (2 - hours_before) * HOUR
    cells = [
        "lane=reading-writer",
        "src=reading",
        "actor=node:node_reading_writer_effect",
        "model=none",
        f"piece={piece}",
        f"verdict={verdict}",
        "outcome=read",
        f"reason={reason}",
        f"window_start={stamp(window_start)}",
        f"key=seed-{piece}-{hours_before}",
    ]
    if drill:
        cells.append("drill=yes")
    return (
        f"{stamp(window_start + HOUR + timedelta(minutes=15))} | STATUS | "
        + " | ".join(cells)
        + " | text"
    )


def _third_run_after(history: list[str]) -> InMemoryLedger:
    ledger = InMemoryLedger(history)
    _hourly_run(ledger, 2)
    return ledger


def _live_row(hours_before: int = 2) -> str:
    """A live-lane row stamped inside the 24-hour window before the run."""
    ts = RUN_AT - timedelta(hours=hours_before)
    return f"{stamp(ts)} | STATUS | lane={LIVE} | text"


def _three_red_readings() -> list[str]:
    return [
        _seeded_reading(6, 3, reason=STALE_6),
        _seeded_reading(6, 2, reason=STALE_6),
        _seeded_reading(6, 1, reason=STALE_6),
    ]


def test_owner_msg_addresses_live_lane() -> None:
    """MSG for piece 6 contains to=<LIVE> and not to=orchestrator."""
    history = [_live_row(), *_three_red_readings()]
    ledger = _third_run_after(history)
    piece6_msgs = [m for m in _msgs(ledger) if "piece=6" in m]
    assert len(piece6_msgs) == 1
    msg = piece6_msgs[0]
    assert f"to={LIVE} " in msg
    assert "to=orchestrator |" not in msg


def test_addressee_not_live() -> None:
    """Without a live-lane row the escalation is refused; stale live row also refuses."""
    # No live row at all
    history_no_live = _three_red_readings()
    ledger = InMemoryLedger(history_no_live)
    result = _hourly_run(ledger, 2)
    assert _msgs(ledger) == []
    assert not any("key=piece-" in line for line in ledger.lines)
    assert result.escalation == f"refused:addressee-not-live:{LIVE}"

    # Live row older than 24 hours still gives the refusal
    old_live = _live_row(hours_before=25)
    history_old_live = [old_live, *_three_red_readings()]
    ledger2 = InMemoryLedger(history_old_live)
    result2 = _hourly_run(ledger2, 2)
    assert _msgs(ledger2) == []
    assert not any("key=piece-" in line for line in ledger2.lines)
    assert result2.escalation == f"refused:addressee-not-live:{LIVE}"


def test_key_counts_current_addressee() -> None:
    """Key dedup respects the addressee: prior MSG to=orchestrator does not block to=LIVE."""
    token = reason_token(STALE_6)
    key = f"piece-6-{token}"

    # Prior MSG addressed to orchestrator with the same key
    prior_msg_orch = (
        f"{stamp(RUN_AT - timedelta(hours=1))} | MSG | from=reading-writer | id=x "
        f"| to=orchestrator | ticket=OMN-23588 | piece=6 | key={key} | old"
    )
    history = [_live_row(), prior_msg_orch, *_three_red_readings()]
    ledger = _third_run_after(history)
    piece6_msgs = [m for m in _msgs(ledger) if "piece=6" in m]
    new_live_msgs = [m for m in piece6_msgs if f"to={LIVE}" in m]
    assert len(new_live_msgs) == 1

    # Prior MSG addressed to LIVE with the same key gives no new MSG
    prior_msg_live = (
        f"{stamp(RUN_AT - timedelta(hours=1))} | MSG | from=reading-writer | id=x "
        f"| to={LIVE} | ticket=OMN-23588 | piece=6 | key={key} | old"
    )
    history2 = [_live_row(), prior_msg_live, *_three_red_readings()]
    ledger2 = _third_run_after(history2)
    assert len([m for m in _msgs(ledger2) if "piece=6" in m]) == 1


class _RequestBindingLedger(InMemoryLedger):
    """Binds a request id to the digest of its first rows and refuses a second, different row under it, as the bus does."""

    def __init__(self, lines: list[str]) -> None:
        super().__init__(lines)
        self.bound: dict[str, str] = {}

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        digest = hashlib.sha256(rows.encode()).hexdigest()
        if self.bound.setdefault(request_id, digest) != digest:
            return ModelAppendOutcome(
                status="refused",
                message=f"request id {request_id} already belongs to different rows or principal",
            )
        return super().append(rows, request_id)


def test_key_sent_to_another_lane_escalates_with_a_new_request_id() -> None:
    """A key first sent to a dead mailbox escalates to the live lane under its own request id and the WINDOW line is empty."""
    key = f"piece-6-{reason_token(STALE_6)}"
    old_request = str(uuid.uuid5(uuid.NAMESPACE_URL, f"unowned-reading|{key}"))
    old_row = (
        f"{stamp(RUN_AT - timedelta(hours=1))} | MSG | from=reading-writer | id=x "
        f"| to=orchestrator | ticket=OMN-23588 | piece=6 | key={key} | old"
    )
    ledger = _RequestBindingLedger([_live_row(), *_three_red_readings()])
    seeded = ledger.append(old_row + "\n", old_request)
    assert seeded.ok
    result = _hourly_run(ledger, 2)
    live_msgs = [m for m in _msgs(ledger) if "piece=6" in m and f"to={LIVE} " in m]
    assert len(live_msgs) == 1
    assert result.escalation == ""
