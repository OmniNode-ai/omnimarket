# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A branch hold nearing branch_until is a finding before it lapses (OMN-26853).

The landing controller's branch install holds the copy until ``branch_until``. The branch's pull
request stays open until it merges, so a hold that runs out first lets the next refresh install
main over the branch (OMN-19998: four unmerged changes dropped). The alarm fires inside
``hold_lapse_warn_minutes`` (90) before the stamp and names the extension and the landing path.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from omnimarket.nodes.node_silent_failure_alarm_compute.handlers.handler_running_vs_merged_alarm import (
    HandlerRunningVsMergedAlarm,
    request_from_fleet,
)

HOLD_UNTIL = "2026-10-25T08:24:49Z"
OBSERVED = "matches none of the last 50 controller commits on origin/main; installed 53aef241cbce"
LAPSE_LOOP = "running-vs-merged:controller-hold-lapse:h200:landing-controller"


def _fleet(
    observed: str = OBSERVED, record: dict[str, object] | None = None
) -> dict[str, object]:
    item: dict[str, object] = {
        "key": "controller:landing-controller",
        "kind": "controller",
        "observed": observed,
        "first_seen_at": "2026-10-23T11:21:40Z",
        "verdict": "DRIFT",
    }
    if record is not None:
        item["install_record"] = record
    return {
        "folded_at": "2026-10-25T05:15:37Z",
        "hosts": [{"host": "h200", "open": [item]}],
    }


def _decide(fleet: dict[str, object], now: str):
    fleet = {**fleet, "folded_at": now}
    request = request_from_fleet(
        fleet, datetime.fromisoformat(now.replace("Z", "+00:00"))
    )
    return HandlerRunningVsMergedAlarm().handle(request)


def _declared() -> str:
    return f"{OBSERVED}; branch-held until {HOLD_UNTIL} by INSTALLED-FROM-BRANCHES.txt"


def test_a_declared_hold_ending_in_forty_five_minutes_is_missing_with_the_extension() -> (
    None
):
    result = _decide(_fleet(_declared()), "2026-10-25T07:39:49Z")
    assert result.state == "MISSING"
    (finding,) = result.findings
    assert finding.loop == LAPSE_LOOP
    assert HOLD_UNTIL in finding.why
    assert "--branch-hours" in finding.fix
    assert "install.sh" in finding.fix
    # the hold itself is still reported until it passes
    assert len(result.held) == 1
    assert result.held[0].until == HOLD_UNTIL


def test_a_hold_with_hours_left_raises_nothing() -> None:
    result = _decide(_fleet(_declared()), "2026-10-25T05:20:00Z")
    assert result.state == "OK"
    assert result.findings == ()


def test_a_hold_exactly_ninety_minutes_out_raises_nothing() -> None:
    result = _decide(_fleet(_declared()), "2026-10-25T06:54:49Z")
    assert result.findings == ()


def test_a_recorded_hold_ending_soon_is_missing_too(tmp_path: Path) -> None:
    path = tmp_path / "landing_install.json"
    path.write_text(
        json.dumps(
            {"clone": "c", "branch_until": HOLD_UNTIL, "branch_source": "bfe3a404"}
        ),
        encoding="utf-8",
    )
    record = json.loads(path.read_text(encoding="utf-8"))
    result = _decide(_fleet(OBSERVED, record), "2026-10-25T08:00:00Z")
    assert [f.loop for f in result.findings] == [LAPSE_LOOP]


def test_a_passed_hold_is_the_ordinary_missing_not_a_lapse_warning() -> None:
    result = _decide(_fleet(_declared()), "2026-10-25T08:24:50Z")
    assert [f.loop for f in result.findings] == [
        "running-vs-merged:controller:h200:landing-controller"
    ]
