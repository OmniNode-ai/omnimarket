# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm's fix-lane brief reads the ledger over the bus when the unit declares no ledger file (OMN-23280).

The recorded case: the merged alarm unit refused its fix-lane dispatch with ``ONEX_LEDGER_PATH is not set``
because ``lane_brief.py`` takes its ledger as a file and the unit declares none. Declaring one is refused by
the ledger-file census ratchet, so the alarm reads its window of rows through its bus ledger and hands the
readers a snapshot beside the brief as ``--ledger``. The stand-in ``lane_brief.py`` here refuses exactly as
the real one does when it is given neither ``--ledger`` nor the variable, and the tick runs with the variable unset.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.job_exit_brief import (
    prepare_job_brief,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
)
from tests.helpers.fake_alarm_ledger import LEDGER_FIXTURE_NAME
from tests.nodes.node_silent_failure_alarm_effect.test_job_exit_brief_checked_omn18603 import (
    _options,
    _tick,
    _wait_for,
)

pytestmark = pytest.mark.unit

SEEDED = (
    "2026-12-16T09:00:00Z | MSG | from=seed | to=all | marker=window-row-over-the-bus"
)

REQUIRES_LEDGER = """import sys
args = sys.argv[1:]
ledger = args[args.index("--ledger") + 1] if "--ledger" in args else ""
if not ledger:
    print("the ledger is not set and --ledger was not given (no default)", file=sys.stderr)
    sys.exit(2)
cmd = next(a for a in args if a in ("constraints", "ticket-text", "check"))
rows = open(ledger, encoding="utf-8").read()
if cmd == "constraints":
    print("## 3a. Constraints\\n\\nROUTE: band=B3 score=10 dims=S2A1R1V2N1C1J1 dest=lab model=sonnet effort=high")
    print("inbox rows: " + str(rows.count("marker=window-row-over-the-bus")))
elif cmd == "ticket-text":
    print("ticket-text: OMN-19998 read=2026-12-06T00:00:00Z")
else:
    text = open(args[args.index("check") + 1], encoding="utf-8").read()
    if "inbox rows: 0" in text:
        print("REFUSED the seeded window row was not read")
        sys.exit(3)
"""


def _needing_a_ledger(options: ModelSilentFailureAlarmOptions) -> None:
    script = options.lane_brief_root / "skills/lane-brief/scripts/lane_brief.py"
    script.write_text(REQUIRES_LEDGER, encoding="utf-8")
    ledger = options.registry_root / LEDGER_FIXTURE_NAME
    ledger.write_text(ledger.read_text(encoding="utf-8") + SEEDED + "\n")


def test_the_brief_reads_the_ledger_over_the_bus_with_no_ledger_file_declared(
    tmp_path: Path,
) -> None:
    options, calls = _options(tmp_path, 1, dispatch=True)
    _needing_a_ledger(options)
    rows = _tick(options)
    assert len(_wait_for(calls, 1)) == 1, [r for r in rows if "class=job-exit" in r]
    friction = next(r for r in rows if "class=job-exit" in r)
    assert "lane job-exit-fix dispatched for episode" in friction
    assert "--ledger was not given" not in friction
    [snapshot] = (tmp_path / "briefs").glob(f"*.ledger/{min(GOVERNED_LEDGER_NAMES)}")
    assert "marker=window-row-over-the-bus" in snapshot.read_text(encoding="utf-8")


def test_an_unread_ledger_window_refuses_the_brief(tmp_path: Path) -> None:
    options, _ = _options(tmp_path, 1, dispatch=True)

    def unread(window_hours: int) -> str:
        raise LedgerRowsUnreadableError("the rows loader answered no rows")

    refusal = prepare_job_brief(
        "body",
        lane="job-exit-fix-x",
        ticket="OMN-19998",
        model="sonnet",
        brief_path=tmp_path / "briefs" / "x.md",
        root=options.lane_brief_root,
        ledger_rows=unread,
        ledger_range=lambda *_range: "",
    )
    assert refusal is not None
    assert refusal.startswith("REMOTE-LANE-BRIEF-UNCHECKED")
    assert "ledger window not read over the bus" in refusal
