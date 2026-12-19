# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pull request is a latest-state subject (OMN-27462).

A handoff or the freeze gate asks for one PR's newest CLAIM, TERMINAL, STATUS, MSG or HOLD row. The
answer is one keyed read of the latest table (subject kind ``pr``), never a scan of a ledger window.
Golden chain: a row naming ``pr=<repo>#<n>`` writes a pr entry and a request naming the pr reads
exactly that subject. Error chain: a row with ``pr=none`` writes no pr entry, and a request naming a
pr with lanes is refused. The failing control is the merge base, where no entry has subject kind pr.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers.work_ledger_latest_fold import latest_entries_for_row
from omnimarket.models.work_ledger_query import EnumWorkLedgerLatestSubject
from tests.unit.nodes.node_work_ledger_query_effect.test_latest_state_query import (
    LatestReader,
    _ask,
    _handler,
    _row,
    _tracked,
)

pytestmark = pytest.mark.unit

PR = "omnimarket#7725"
ROWS = [
    "2026-11-10T10:00:00Z | CLAIM | lane=alpha | ticket=OMN-1 | repo=omnimarket | est ~1 lane-hours; displaces x; (OMN-1) | work",
    f"2026-11-10T10:30:00Z | TERMINAL | lane=alpha | ticket=OMN-1 | pr={PR} | friction=none | outcome=handed-off | done",
    f"2026-11-10T10:40:00Z | MSG | from=alpha | to=landing-controller | id=2026-11-10T10:40:00Z-alpha | pr={PR} | head=abc | needs=land | hand off",
    "2026-11-10T11:00:00Z | TERMINAL | lane=beta | ticket=OMN-2 | pr=none | friction=none | outcome=done | no pr",
    "2026-11-10T11:10:00Z | TERMINAL | lane=gamma | ticket=OMN-3 | pr=omnimarket#7726 | friction=none | outcome=done | other pr",
]


def test_ledger_pr_point_query_reads_only_that_prs_subject() -> None:
    reader = LatestReader(ROWS)
    result = _handler(reader).handle(_ask(pr=PR))
    assert result.status == "ok"
    assert [(e.subject_kind, e.subject, e.row_type) for e in result.latest] == [
        (EnumWorkLedgerLatestSubject.PR, PR, "MSG"),
        (EnumWorkLedgerLatestSubject.PR, PR, "TERMINAL"),
    ]
    (query,) = reader.queries
    assert query.subject_kind is EnumWorkLedgerLatestSubject.PR
    assert query.subjects == (PR,)


def test_ledger_pr_point_query_entry_carries_the_cells_a_handoff_decides_on() -> None:
    result = _handler(LatestReader(ROWS)).handle(_ask(pr=PR, kinds=("TERMINAL",)))
    (entry,) = result.latest
    assert (entry.lane, entry.ticket, entry.pr, entry.outcome) == (
        "alpha",
        "OMN-1",
        PR,
        "handed-off",
    )


def test_ledger_pr_point_query_the_fold_writes_no_pr_entry_for_pr_none() -> None:
    entries = latest_entries_for_row(_row(ROWS[3]), _tracked())
    assert {e.subject_kind for e in entries} == {
        EnumWorkLedgerLatestSubject.LANE,
        EnumWorkLedgerLatestSubject.TICKET,
    }


def test_ledger_pr_point_query_a_pr_with_lanes_is_refused() -> None:
    result = _handler(LatestReader(ROWS)).handle(_ask(pr=PR, lanes=("alpha",)))
    assert result.status == "error"
    assert result.error is not None
    assert "not several" in result.error
