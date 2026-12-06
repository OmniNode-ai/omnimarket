# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook-capture fix-cause row reads the live queue depth, never a literal frozen in the contract (OMN-26925).

Falsifier: the STATUS row names the queued count the reader returns now; a reader that cannot read says so
instead of printing a number; a contract cause that is a frozen literal for a live-depth source is refused.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lab_alarm.adapters.capture_queue_depth import (
    FileCaptureQueueDepth,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    load_alarm_severity_table,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_alarm_digest import (
    render_fix_cause_status_row,
)
from omnimarket.nodes.node_lab_alarm.models.model_alarm_severity import (
    ModelAlarmSeverityTable,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT = _ROOT / "src/omnimarket/nodes/node_lab_alarm/contract.yaml"
_NOW = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
_CONDITION = "hook_capture_not_delivering"


def _row(table: ModelAlarmSeverityTable, queued: int | None) -> str:
    return render_fix_cause_status_row(
        table=table,
        lane="lab-alarm",
        actor="actor",
        stamp=_NOW,
        request_id="req",
        queued=queued,
    )


def test_status_row_names_the_live_queue_depth_not_a_frozen_literal() -> None:
    table = load_alarm_severity_table()
    row = _row(table, 10)
    assert "hook capture not delivering: 10 queued" in row
    assert "9,699" not in row
    assert "hook capture not delivering: 11 queued" in _row(table, 11)


def test_status_row_says_unread_when_the_depth_cannot_be_read() -> None:
    row = _row(load_alarm_severity_table(), None)
    assert "queue depth unread" in row
    assert "0 queued" not in row


def test_contract_holds_no_frozen_count_for_the_live_source() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    source = next(s for s in contract["alarm_sources"] if s["condition"] == _CONDITION)
    assert "9,699" not in source["review_name"]
    assert "{queued}" in source["cause"]


def test_frozen_cause_for_a_live_source_is_refused_at_load() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    for source in contract["alarm_sources"]:
        if source["condition"] == _CONDITION:
            source["cause"] = "hook capture not delivering: 9,699 queued"
    with pytest.raises(ValueError, match="queued"):
        ModelAlarmSeverityTable.model_validate(
            {
                "sources": contract["alarm_sources"],
                "routing": contract["alarm_routing"],
            }
        )


def test_file_reader_counts_journal_records_and_refuses_to_guess(
    tmp_path: Path,
) -> None:
    journal = tmp_path / "hook_emit_journal"
    journal.mkdir()
    for n in range(3):
        (journal / f"{n}.json").write_text("{}", encoding="utf-8")
    (journal / "note.txt").write_text("x", encoding="utf-8")
    assert FileCaptureQueueDepth(journal).queued() == 3
    assert FileCaptureQueueDepth(tmp_path / "absent").queued() is None
