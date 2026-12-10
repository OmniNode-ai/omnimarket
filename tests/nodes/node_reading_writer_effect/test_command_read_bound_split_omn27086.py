# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27086: a read the ledger node refuses for its answer bound is read again in smaller windows.

The dev stall responder asks 24 h of CLAIM rows with limit 20000; the read node refuses an answer larger than its byte
bound ("the rows answer would be N bytes against the bound of M bytes"), so every run failed with WorkLedgerQueryError.
The command source now halves the window on that refusal and merges the halves; any other refusal still fails by name.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta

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
