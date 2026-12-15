# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27494: the sweep closes a finished lane whose own TERMINAL the ledger refused.

The recorded case is a remote lane that ended ``done`` with exit 0 and a CLAIM, whose runner TERMINAL
carried a free-text ``delegation_reason`` the ledger's closed list refuses. The CLAIM stayed open, so
placement refused every later worker on the ticket. The sweep writes one TERMINAL that closes the CLAIM
with a reason from the closed list that is true for the receipt.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from omnimarket.models.model_lane_terminal_close import ModelLaneTerminalCloseCommand
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_terminal_close import (
    HandlerLaneTerminalClose,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
    evidence_row_from_text,
)
from tests.nodes.node_lane_result_sweep_effect.lane_result_sweep_support import (
    SINCE,
    SWEEP_AT,
    claim,
    overlay,
    stamp,
    terminal,
)

LANE = "q-labregauth-1800c"
TICKET = "OMN-27641"
CLAIM_AT = SWEEP_AT - timedelta(hours=3)
REFUSED = (
    "REFUSED 65 grammar: OMN-19256 row grammar rejected append"
    " -- line 1: delegated=0 delegation_reason=route-unavailable:no-text-or-code-step-reached is not in"
    " the closed list (OMN-27494, RULING 2026-12-12T17:51:35Z)"
)


def _receipt(**changes: Any) -> dict[str, Any]:
    """The recorded receipt of the lane, trimmed to the cells the sweep reads."""
    receipt: dict[str, Any] = {
        "lane": LANE,
        "ticket": TICKET,
        "run_id": f"rlane-{LANE}-d5336d",
        "host": "box-1",
        "parent": "orchestrator-31d9-swarm",
        "status": "done",
        "exit_code": 0,
        "final": True,
        "outcome": "blocked",
        "ledger": {
            "claim": stamp(CLAIM_AT),
            "terminal": None,
            "terminal_output": REFUSED,
        },
    }
    receipt.update(changes)
    return receipt


def _store(tmp_path: Path, receipt: dict[str, Any]) -> Path:
    lane_dir = tmp_path / receipt["lane"]
    lane_dir.mkdir(parents=True, exist_ok=True)
    (lane_dir / f"{receipt['run_id']}.json").write_text(json.dumps(receipt))
    return tmp_path


def _close(
    tmp_path: Path, receipt: dict[str, Any], lines: list[str], write: bool = True
) -> tuple[Any, InMemoryLedger]:
    ledger = InMemoryLedger(lines)
    handler = HandlerLaneTerminalClose(
        overlay=overlay(),
        ledger=ledger,
        appender=ledger if write else None,
        clock=lambda: SWEEP_AT,
    )
    result = handler.handle(
        ModelLaneTerminalCloseCommand(
            correlation_id="test-corr",
            since=SINCE,
            receipts_dir=_store(tmp_path, receipt),
            write=write,
        )
    )
    return result, ledger


def test_closes_the_open_claim_with_a_closed_list_reason(tmp_path: Path) -> None:
    result, ledger = _close(tmp_path, _receipt(), [claim(LANE, CLAIM_AT, TICKET)])

    assert result.status == "completed"
    assert result.would_close == 1
    assert result.closed == 1
    row = evidence_row_from_text(ledger.lines[-1])
    assert row is not None
    assert row.row_type == "TERMINAL"
    assert row.cells["lane"] == LANE
    assert row.cells["closes-claim"] == stamp(CLAIM_AT)
    assert row.cells["outcome"] == "blocked"
    assert row.cells["closed-by"] == "lane-result-sweep"
    assert row.cells["delegated"] == "0"
    assert row.cells["delegation_reason"] == "not-attempted:blocked"
    assert "runs" not in row.cells


def test_dry_mode_counts_and_writes_nothing(tmp_path: Path) -> None:
    lines = [claim(LANE, CLAIM_AT, TICKET)]
    result, ledger = _close(tmp_path, _receipt(), lines, write=False)

    assert (result.would_close, result.closed) == (1, 0)
    assert ledger.lines == lines


def test_a_lane_that_wrote_its_terminal_is_left_alone(tmp_path: Path) -> None:
    own = terminal(LANE, CLAIM_AT + timedelta(hours=1), "done", ticket=TICKET)
    own += f" | closes-CLAIM={stamp(CLAIM_AT)}"
    result, ledger = _close(tmp_path, _receipt(), [claim(LANE, CLAIM_AT, TICKET), own])

    assert result.would_close == 0
    assert len(ledger.lines) == 2


def test_a_second_pass_closes_nothing_more(tmp_path: Path) -> None:
    lines = [claim(LANE, CLAIM_AT, TICKET)]
    _close(tmp_path, _receipt(), lines)
    ledger = InMemoryLedger(lines)
    first = HandlerLaneTerminalClose(
        overlay=overlay(), ledger=ledger, appender=ledger, clock=lambda: SWEEP_AT
    )
    command = ModelLaneTerminalCloseCommand(
        correlation_id="c", since=SINCE, receipts_dir=tmp_path, write=True
    )
    assert first.handle(command).closed == 1
    assert first.handle(command).would_close == 0


def test_a_running_or_exitless_receipt_is_not_closed(tmp_path: Path) -> None:
    running = _receipt(status="running", exit_code=None)
    result, _ = _close(tmp_path, running, [claim(LANE, CLAIM_AT, TICKET)])
    assert result.would_close == 0


def test_a_failed_receipt_closes_failed_with_a_listed_reason(tmp_path: Path) -> None:
    failed = _receipt(status="failed", exit_code=1, outcome=None)
    result, ledger = _close(tmp_path, failed, [claim(LANE, CLAIM_AT, TICKET)])

    assert result.closed == 1
    row = evidence_row_from_text(ledger.lines[-1])
    assert row is not None
    assert row.cells["outcome"] == "failed"
    assert row.cells["delegation_reason"] == "not-attempted:unknown"


def test_a_later_terminal_without_a_closes_cell_still_closes_the_claim(
    tmp_path: Path,
) -> None:
    """The reconciler closes a CLAIM with a TERMINAL that names it in text, not in a closes-CLAIM cell."""
    reconciled = (
        f"{stamp(CLAIM_AT + timedelta(hours=2))} | TERMINAL | lane={LANE} | ticket={TICKET}"
        f" | actor=script:ledger-reconciler | friction=none | closes the CLAIM row"
    )
    result, ledger = _close(
        tmp_path, _receipt(), [claim(LANE, CLAIM_AT, TICKET), reconciled]
    )

    assert result.would_close == 0
    assert len(ledger.lines) == 2
