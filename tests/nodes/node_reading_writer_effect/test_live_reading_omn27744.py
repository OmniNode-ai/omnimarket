# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded dev-lane reading of the owner escalation, counted by addressee (OMN-27744).

It reads the rows recorded from the running ledger, not the running ledger itself: a hosted runner cannot reach it.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

READING = (
    Path(__file__).resolve().parents[3]
    / "contracts/evidence/OMN-27744/ac4-reading.json"
)
LIVE = "orchestrator-31d9-swarm"
DEAD = "orchestrator"


def _by_addressee(prefix: str) -> Counter[str]:
    rows = json.loads(READING.read_text(encoding="utf-8"))["owner_msg_rows"]
    return Counter(row["to"] for row in rows if row["ts"].startswith(prefix))


def test_recorded_window_addresses_only_the_live_lane() -> None:
    window = json.loads(READING.read_text(encoding="utf-8"))["window"]
    counts = _by_addressee(window["hour_utc"])
    assert counts[LIVE] >= 1
    assert counts[DEAD] == 0
    rows = json.loads(READING.read_text(encoding="utf-8"))["owner_msg_rows"]
    (msg,) = [row for row in rows if row["ts"] == window["owner_msg_ts"]]
    assert msg["to"] == LIVE
    assert msg["piece"] == window["red_piece"]
    assert window["red_verdict"] == "NOT_WORKING"


def test_counter_sees_the_dead_addressee_before_the_fix() -> None:
    """Positive control: the same count finds the rows sent to the dead name."""
    day = json.loads(READING.read_text(encoding="utf-8"))["control_day_before_fix"]
    assert _by_addressee(day)[DEAD] == 5
