# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A commitment row carries a due time, and the successor list is built from the rows (OMN-23013 AC1).

A hand-over that copies a free-text open list loses what it leaves out. Here the list is folded from the rows: every
unfinished commitment, the earliest due first, the overdue ones marked.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.models.commitment import (
    ModelCommitmentLedgerRequest,
    ModelCommitmentLedgerResult,
)
from omnimarket.nodes.node_commitment_ledger_compute.handlers.handler_commitment_ledger import (
    HandlerCommitmentLedger,
)

pytestmark = pytest.mark.unit


def _handle(**fields: object) -> ModelCommitmentLedgerResult:
    return HandlerCommitmentLedger().handle(
        ModelCommitmentLedgerRequest.model_validate(fields)
    )


def _line(rules, now, *, minutes_ago: float = 60, **fields: object) -> str:
    request: dict[str, object] = {
        "operation": "build_open_row",
        "rules": rules,
        "now": now - timedelta(minutes=minutes_ago),
        "lane": "planner-1",
        "ask": "Place the repair",
        "owner": "writer-1",
        "check": "uv run onex host-read",
    }
    request.update(fields)
    result = _handle(**request)
    assert result.row is not None, result.refusals
    return result.row


def _reading(now, cid: str, status: str, exit_code: int = 0) -> str:
    cells = f"lane=runner | kind=commitment | commitment={cid} | status={status}"
    if status != "withdrawn":
        cells += f" | exit={exit_code}"
    return f"{now:%Y-%m-%dT%H:%M:%SZ} | STATUS | {cells} | text"


def _stamp(at) -> str:
    return f"{at:%Y-%m-%dT%H:%M:%SZ}"


def _successor(rules, now, *lines: str) -> ModelCommitmentLedgerResult:
    return _handle(operation="successor_list", rules=rules, now=now, ledger_lines=lines)


def test_an_open_row_carries_its_due_time(commitment_rules, now) -> None:
    due = _stamp(now + timedelta(hours=2))
    line = _line(commitment_rules, now, due=due)
    assert f" | due={due} | " in line
    assert grammar.row_refusals(line) == []
    (commitment,) = _successor(commitment_rules, now, line).commitments
    assert commitment.due == now + timedelta(hours=2)


@pytest.mark.parametrize(
    "due", ["tomorrow", "2026-11-07", "2026-11-07T16:00:00", "2026-13-07T16:00:00Z"]
)
def test_a_due_time_that_is_no_utc_stamp_is_refused(
    commitment_rules, now, due: str
) -> None:
    result = _handle(
        operation="build_open_row",
        rules=commitment_rules,
        now=now,
        lane="planner-1",
        ask="Place the repair",
        owner="writer-1",
        check="uv run onex host-read",
        due=due,
    )
    assert result.row is None
    assert any("due=" in reason for reason in result.refusals), result.refusals


def test_an_unreadable_due_cell_keeps_the_commitment_and_names_it(
    commitment_rules, now
) -> None:
    good = _line(commitment_rules, now, due=_stamp(now))
    broken = good.replace(f"due={_stamp(now)}", "due=soon")
    result = _successor(commitment_rules, now, broken)
    (commitment,) = result.commitments
    assert commitment.due is None
    assert any("due" in note for note in result.malformed), result.malformed


def test_the_successor_list_is_every_unfinished_commitment_earliest_due_first(
    commitment_rules, now
) -> None:
    def opened(lane: str, minutes_ago: float, due_in_hours: int | None) -> str:
        due = (
            "" if due_in_hours is None else _stamp(now + timedelta(hours=due_in_hours))
        )
        return _line(commitment_rules, now, minutes_ago=minutes_ago, lane=lane, due=due)

    lines = [
        opened("undated-new", 10, None),
        opened("later", 60, 5),
        opened("overdue", 60, -1),
        opened("undated-old", 90, None),
        opened("done", 60, -3),
        opened("dropped", 60, -3),
        opened("came-back", 60, 1),
    ]
    cids = [line.split("commitment=")[1].split(" | ")[0] for line in lines]
    by_lane = {cid.split("Z-", 1)[1]: cid for cid in cids}
    lines += [
        _reading(now, by_lane["done"], "verified"),
        _reading(now, by_lane["dropped"], "withdrawn"),
        _reading(now, by_lane["came-back"], "regressed", 1),
    ]
    result = _successor(commitment_rules, now, *lines)
    assert [c.commitment_id for c in result.commitments] == [
        by_lane[lane]
        for lane in ("overdue", "came-back", "later", "undated-old", "undated-new")
    ]
    assert result.overdue == (by_lane["overdue"],)
    assert len(result.successor_lines) == 5
    assert result.successor_lines[0].startswith(by_lane["overdue"])
    assert "overdue=yes" in result.successor_lines[0]
    assert "overdue=no" in result.successor_lines[1]


def test_lines_that_are_not_commitment_rows_leave_an_empty_list(
    commitment_rules, now
) -> None:
    result = _successor(
        commitment_rules,
        now,
        "# a heading",
        "",
        f"{_stamp(now)} | STATUS | lane=x | ticket=OMN-1 | text",
    )
    assert result.commitments == ()
    assert result.successor_lines == ()
    assert result.malformed == ()
