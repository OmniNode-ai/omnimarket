# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27086: a read the ledger node refuses for its answer bound is read again in smaller windows.

The dev stall responder asks 24 h of CLAIM rows with limit 20000; the read node refuses an answer larger than its byte
bound ("the rows answer would be N bytes against the bound of M bytes"), so every run failed with WorkLedgerQueryError.
The command source now halves the window on that refusal and merges the halves; any other refusal still fails by name.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerRowSource,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import ModelLedgerQuery

pytestmark = pytest.mark.unit

END = datetime(2026, 12, 10, 18, 0, 0, tzinfo=UTC)
# A fake read command: it refuses a window over 6 hours with the node's bound text and answers a smaller one with the
# rows of the fixed ledger whose stamp falls inside it.
SCRIPT = r"""
import json, sys
from datetime import datetime, timedelta
req = json.load(sys.stdin)
f = "%Y-%m-%dT%H:%M:%SZ"
s, u = datetime.strptime(req["since"], f), datetime.strptime(req["until"], f)
if u - s > timedelta(hours=6):
    sys.stderr.write("Work-ledger read refused (WorkLedgerQueryError): Ledger node refused the request: the rows answer "
                     "would be 2113864 bytes against the bound of 917516 bytes, so it was not sent; set limit=552\n")
    sys.exit(1)
rows = []
for h in range(0, 24):
    t = datetime(2026, 12, 9, 18, 0, 0) + timedelta(hours=h, minutes=30)
    if s <= t <= u:
        rows.append({"raw_row": t.strftime(f) + " | CLAIM | lane=l%d | ticket=OMN-1 | x" % h,
                     "projected_at": t.strftime(f)})
print(json.dumps({"status": "ok", "rows": rows}))
"""
REFUSED_OTHER = "import sys\nsys.stderr.write('Work-ledger read refused (ProjectionUnavailable)\\n')\nsys.exit(1)\n"


def _query() -> ModelLedgerQuery:
    return ModelLedgerQuery(
        since=END - timedelta(hours=24), until=END, row_type="CLAIM"
    )


def test_a_bound_refusal_is_read_again_in_halves_and_merged() -> None:
    read = CommandLedgerRowSource([sys.executable, "-c", SCRIPT], 30, 20000).read(
        _query()
    )
    assert read.error is None
    lanes = sorted(row.lane or "" for row in read.rows)
    assert lanes == sorted(f"l{h}" for h in range(24))


def test_another_refusal_still_fails_by_name() -> None:
    read = CommandLedgerRowSource(
        [sys.executable, "-c", REFUSED_OTHER], 30, 20000
    ).read(_query())
    assert read.error == "read-command-exit-1:ProjectionUnavailable"


def test_ledger_read_halves_refused_window_and_returns_rows_in_order_without_duplicates() -> (
    None
):
    """OMN-27273 AC1: the halves' rows come back merged, in stamp order, a row on the cut second once."""
    read = CommandLedgerRowSource([sys.executable, "-c", SCRIPT], 30, 20000).read(
        _query()
    )
    assert read.error is None
    stamps = [row.raw.split(" | ")[0] for row in read.rows]
    assert stamps == sorted(stamps)
    assert len(stamps) == len(set(stamps)) == 24


# Refuses every window over one second, so the cut stops at the smallest size and the refusal stands.
ALWAYS_BOUND = (
    "import sys\n"
    "sys.stderr.write('Work-ledger read refused (WorkLedgerQueryError): the rows answer would be 2113864 bytes "
    "against the bound of 917516 bytes\\n')\n"
    "sys.exit(1)\n"
)


def test_ledger_read_smallest_window_refusal_names_the_window_not_an_empty_answer() -> (
    None
):
    """OMN-27273 AC2: a window still refused at the smallest size is a typed error naming it, never rows or a hang."""
    query = ModelLedgerQuery(
        since=END - timedelta(seconds=1), until=END, row_type="CLAIM"
    )
    read = CommandLedgerRowSource([sys.executable, "-c", ALWAYS_BOUND], 30, 20000).read(
        query
    )
    assert read.rows == ()
    assert (
        read.error
        == "read-window-over-answer-bound:2026-12-10T17:59:59Z/2026-12-10T18:00:00Z"
    )


# A window refused at every size is read once per cut: 13 commands from 24 h down to the window that ends the read.
READS_PER_CUT = 13


@pytest.fixture
def commands_run(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """One entry per read command run. The run past the last cut fails the test there, not thousands of commands later."""
    real_run = subprocess.run
    calls: list[None] = []

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(None)
        if len(calls) > READS_PER_CUT:
            pytest.fail(f"the read ran more than {READS_PER_CUT} commands")
        return real_run(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    return calls


@pytest.mark.usefixtures("commands_run")
def test_ledger_read_smallest_window_refusal_after_the_splits_are_spent() -> None:
    """The whole 24 h window refused at every size ends on a named window after the split budget, not a loop."""
    read = CommandLedgerRowSource([sys.executable, "-c", ALWAYS_BOUND], 30, 20000).read(
        _query()
    )
    assert read.rows == ()
    assert read.error is not None
    assert read.error.startswith("read-window-over-answer-bound:2026-12-")


def test_ledger_read_smallest_window_refusal_reads_one_half_per_cut(
    commands_run: list[None],
) -> None:
    """OMN-27273 AC6: one failed half is the answer, so a window refused at every size costs one read per cut."""
    read = CommandLedgerRowSource([sys.executable, "-c", ALWAYS_BOUND], 30, 20000).read(
        _query()
    )
    assert read.error == (
        "read-window-over-answer-bound:2026-12-09T18:00:00Z/2026-12-09T18:00:21Z"
    )
    assert len(commands_run) == READS_PER_CUT
