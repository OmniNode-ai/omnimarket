# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A stopped fix episode reopens when its blocker text changes (OMN-27384).

The last four fix dispatches for the orchestrator host stopped on REMOTE-LANE-BRIEF-UNCHECKED on 2026-12-06 and
were never retried: the dispatch record held the cause inside its redispatch window, so the stopped lane was
treated as an episode still standing. A lane that stopped with a blocker text the record has not answered is
redispatched; the same text again waits for the window.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelDriftOwnerRequest,
)

from .support import item, rig

pytestmark = pytest.mark.unit

CAUSE = "host-drift:h-example:env-file:host-env"
#: Inside the 24 h redispatch window of the fixed clock (2026-11-13T16:00:00Z).
RECENT = "2026-11-13T10:00:00Z"
BLOCKER_KEY = f"{CAUSE}#blocker"


def _pass(r: Any) -> Any:
    return r.handler.handle(ModelDriftOwnerRequest(dry_run=False))


def test_a_stopped_episode_with_a_new_blocker_text_is_redispatched() -> None:
    r = rig((item(),), record={CAUSE: RECENT})
    r.live.stopped_blockers = {CAUSE: "REMOTE-LANE-BRIEF-UNCHECKED: no stamp"}
    result = _pass(r)
    assert [x.started for x in result.lanes] == [True]
    assert r.record.record[BLOCKER_KEY] == "REMOTE-LANE-BRIEF-UNCHECKED: no stamp"
    assert r.record.record[CAUSE] == "2026-11-13T16:00:00Z"


def test_the_same_blocker_text_stays_inside_the_window() -> None:
    r = rig((item(),), record={CAUSE: RECENT})
    r.live.stopped_blockers = {CAUSE: "same text"}
    assert [x.started for x in _pass(r).lanes] == [True]
    r.record.record[CAUSE] = RECENT
    again = _pass(r)
    assert again.lanes == ()
    assert [s.reason for s in again.skipped] == ["already-dispatched"]


def test_a_changed_blocker_text_reopens_again() -> None:
    r = rig((item(),), record={CAUSE: RECENT, BLOCKER_KEY: "old text"})
    r.live.stopped_blockers = {CAUSE: "new text"}
    assert [x.started for x in _pass(r).lanes] == [True]
    assert r.record.record[BLOCKER_KEY] == "new text"


def test_no_stopped_episode_keeps_the_window() -> None:
    r = rig((item(),), record={CAUSE: RECENT})
    assert _pass(r).lanes == ()


def test_a_live_covering_lane_still_blocks_a_reopen() -> None:
    r = rig((item(),), record={CAUSE: RECENT}, covered_causes=(CAUSE,))
    r.live.stopped_blockers = {CAUSE: "new text"}
    assert _pass(r).lanes == ()


def test_the_ledger_reader_takes_the_blocker_line_of_a_stopped_lanes_terminal() -> None:
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.runtime_adapters import (
        _blocker_text,
    )

    rows = [
        {"lane": "l", "type": "TERMINAL", "text": "done x"},
        {
            "lane": "l",
            "type": "TERMINAL",
            "text": "x BLOCKER:  REMOTE-LANE-BRIEF-UNCHECKED   y",
        },
    ]
    assert _blocker_text(rows) == "REMOTE-LANE-BRIEF-UNCHECKED y"
    assert _blocker_text(rows[:1]) == ""
