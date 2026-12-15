# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27494: the sweep closes a finished lane whose runner TERMINAL the ledger refused.

Recorded shape (five whys 2026-12-15): the remote-lane runner wrote its own TERMINAL with a
free-text ``delegation_reason`` (``route-unavailable:none``), the ledger's closed list refused it,
and the lane's CLAIM stayed open, holding its ticket against every later worker. The lane's receipt
says ``status`` done or failed with an ``exit_code``. The sweep writes one TERMINAL from the
receipt, with a reason from the closed list that is true of it.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from pathlib import Path

from omnimarket.models.model_lane_result_sweep import (
    ModelLaneResultSweepCommand,
    ModelLaneRunReceipt,
)
from omnimarket.nodes.node_lane_result_sweep_effect.handlers.handler_lane_result_sweep import (
    HandlerLaneResultSweep,
)
from omnimarket.nodes.node_lane_result_sweep_effect.receipts import (
    DirectoryLaneRunReceipts,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_lane_result_sweep_effect.lane_result_sweep_support import (
    SINCE,
    SWEEP_AT,
    claim,
    overlay,
    stamp,
)

#: The closed list the ledger holds: a route reason names a status or a run id, never ``none``.
CLOSED_LIST = re.compile(
    r"^(?:no-text-or-code|read-only-lane|not-attempted:[A-Za-z0-9._-]+"
    r"|route-refused:[A-Za-z0-9._-]+"
    r"|route-unavailable:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)
CLAIMED = SWEEP_AT - timedelta(hours=2)
TICKET = "OMN-27641"


class _Receipts:
    def __init__(self, *receipts: ModelLaneRunReceipt) -> None:
        self._receipts = receipts

    def read(self) -> tuple[ModelLaneRunReceipt, ...]:
        return self._receipts


def _receipt(
    lane: str = "unstick27641-2125", status: str = "done", exit_code: int | None = 0
) -> ModelLaneRunReceipt:
    return ModelLaneRunReceipt(
        lane=lane, ticket=TICKET, status=status, exit_code=exit_code
    )


def _refused_runner_row(lane: str) -> str:
    """The runner's own row, as the ledger refused it: it never reached the file."""
    return (
        f"{stamp(SWEEP_AT - timedelta(hours=1))} | TERMINAL | lane={lane} | ticket={TICKET}"
        " | outcome=handed-off | delegated=0 delegation_reason=route-unavailable:none"
    )


def _claim(lane: str, worktree: str = "none") -> str:
    return claim(lane, CLAIMED, TICKET) + f" | worktree={worktree}"


def _sweep(
    lines: list[str], *receipts: ModelLaneRunReceipt, write: bool
) -> tuple[HandlerLaneResultSweep, InMemoryLedger, object]:
    ledger = InMemoryLedger(lines)
    sweep = HandlerLaneResultSweep(
        overlay=overlay(),
        ledger=ledger,
        appender=ledger,
        clock=lambda: SWEEP_AT,
        run_receipts=_Receipts(*receipts),
    )
    result = sweep.handle(
        ModelLaneResultSweepCommand(correlation_id="c", since=SINCE, write=write)
    )
    return sweep, ledger, result


def _terminals(ledger: InMemoryLedger) -> list[str]:
    return [line for line in ledger.lines if " | TERMINAL | " in line][-5:]


def test_finished_lane_with_open_claim_gets_one_closing_terminal() -> None:
    lane = "unstick27641-2125"
    _, ledger, result = _sweep([_claim(lane)], _receipt(lane), write=True)
    closing = [t for t in ledger.lines if "closed-by=lane-result-sweep" in t]
    assert len(closing) == 1
    row = closing[0]
    assert " | TERMINAL | " in row
    assert f"lane={lane}" in row
    assert f"ticket={TICKET}" in row
    assert f"closes-CLAIM={stamp(CLAIMED)}" in row
    assert "outcome=done" in row
    refused = re.search(r"delegation_reason=(\S+)", _refused_runner_row(lane))
    assert refused is not None
    assert not CLOSED_LIST.match(refused.group(1))  # the row the ledger refused
    reason = re.search(r"delegation_reason=(\S+)", row)
    assert reason is not None
    assert CLOSED_LIST.match(reason.group(1))
    assert result.closed == (lane,)  # type: ignore[attr-defined]


def test_dry_mode_counts_and_writes_nothing() -> None:
    lanes = ["a-lane-1", "a-lane-2"]
    lines = [_claim(lane) for lane in lanes]
    receipts = [_receipt(lane) for lane in lanes]
    before = list(lines)
    _, ledger, result = _sweep(lines, *receipts, write=False)
    assert ledger.lines == before
    assert result.would_close == tuple(lanes)  # type: ignore[attr-defined]
    assert result.closed == ()  # type: ignore[attr-defined]


def test_failed_receipt_closes_as_failed() -> None:
    lane = "failed-lane-1"
    _, ledger, _ = _sweep([_claim(lane)], _receipt(lane, "failed", 1), write=True)
    assert any("outcome=failed" in t for t in _terminals(ledger))


def test_lane_with_a_terminal_already_is_left_alone() -> None:
    lane = "closed-lane-1"
    done = (
        f"{stamp(SWEEP_AT - timedelta(hours=1))} | TERMINAL | lane={lane} | ticket={TICKET}"
        f" | outcome=done | closes-CLAIM={stamp(CLAIMED)}"
    )
    _, ledger, result = _sweep([_claim(lane), done], _receipt(lane), write=True)
    assert not any("closed-by=lane-result-sweep" in t for t in ledger.lines)
    assert result.closed == ()  # type: ignore[attr-defined]


def test_receipt_without_exit_code_or_unfinished_status_is_not_closed() -> None:
    lines = [_claim("no-exit-1"), _claim("running-1"), _claim("crashed-1")]
    _, ledger, result = _sweep(
        lines,
        _receipt("no-exit-1", "done", None),
        _receipt("running-1", "running", None),
        _receipt("crashed-1", "crashed", None),
        write=True,
    )
    assert result.closed == ()  # type: ignore[attr-defined]
    assert not any("closed-by=lane-result-sweep" in t for t in ledger.lines)


def test_lane_with_no_receipt_is_not_closed() -> None:
    _, ledger, _ = _sweep([_claim("orphan-1")], write=True)
    assert not any("closed-by=lane-result-sweep" in t for t in ledger.lines)


def test_claim_naming_a_worktree_keeps_it_in_the_closing_row() -> None:
    lane = "tree-lane-1"
    _, ledger, _ = _sweep(
        [_claim(lane, "omni_worktrees/OMN-27641/omnimarket")],
        _receipt(lane),
        write=True,
    )
    row = next(t for t in ledger.lines if "closed-by=lane-result-sweep" in t)
    assert "worktree=kept:omni_worktrees/OMN-27641/omnimarket:" in row


def test_second_sweep_closes_nothing_more() -> None:
    lane = "twice-lane-1"
    sweep, ledger, _ = _sweep([_claim(lane)], _receipt(lane), write=True)
    again = sweep.handle(
        ModelLaneResultSweepCommand(correlation_id="c2", since=SINCE, write=True)
    )
    assert again.closed == ()
    assert sum("closed-by=lane-result-sweep" in t for t in ledger.lines) == 1


def test_directory_source_reads_recorded_receipt_files(tmp_path: Path) -> None:
    (tmp_path / "rlane-x-1.json").write_text(
        json.dumps(
            {
                "lane": "unstick27641-2125",
                "ticket": TICKET,
                "status": "done",
                "exit_code": 0,
                "run_id": "rlane-x-1",
            }
        )
    )
    (tmp_path / "rlane-bad.json").write_text("{not json")
    (tmp_path / "rlane-nolane.json").write_text(json.dumps({"status": "done"}))
    receipts = DirectoryLaneRunReceipts(tmp_path).read()
    assert [r.lane for r in receipts] == ["unstick27641-2125"]
    assert receipts[0].exit_code == 0
