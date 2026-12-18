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
    assert r.record.record[BLOCKER_KEY] == f"{CAUSE}|REMOTE-LANE-BRIEF-UNCHECKED"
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
    r = rig((item(),), record={CAUSE: RECENT, BLOCKER_KEY: "old NAME_A"})
    r.live.stopped_blockers = {CAUSE: "new NAME_B"}
    assert [x.started for x in _pass(r).lanes] == [True]


STOPPED_A = (
    "TERMINAL outcome=blocked 2026-12-14T13:58:07Z req=3f20a799-a816-4687-90d9-6e6fe30f6120 "
    "`NODE_PATH` and HOST_ENV_FILE not placed, 12 KB read in 41s"
)
STOPPED_B = (
    "TERMINAL outcome=blocked 2026-12-14T14:41:55Z req=0645f87a-03c3-4d71-bde3-5240a7ade26b "
    "`NODE_PATH` and HOST_ENV_FILE not placed, 13 KB read in 52s"
)
STOPPED_C = STOPPED_B.replace("HOST_ENV_FILE", "OTHER_NAME")


def test_two_stopped_episodes_with_the_same_names_and_other_times_do_not_reopen() -> (
    None
):
    r = rig((item(),), record={CAUSE: RECENT})
    r.live.stopped_blockers = {CAUSE: STOPPED_A}
    assert [x.started for x in _pass(r).lanes] == [True]
    r.record.record[CAUSE] = RECENT
    r.live.stopped_blockers = {CAUSE: STOPPED_B}
    again = _pass(r)
    assert again.lanes == ()
    assert [s.reason for s in again.skipped] == ["already-dispatched"]


def test_a_changed_name_set_reopens() -> None:
    r = rig((item(),), record={CAUSE: RECENT})
    r.live.stopped_blockers = {CAUSE: STOPPED_B}
    assert [x.started for x in _pass(r).lanes] == [True]
    r.record.record[CAUSE] = RECENT
    r.live.stopped_blockers = {CAUSE: STOPPED_C}
    assert [x.started for x in _pass(r).lanes] == [True]


def test_a_missing_operator_consent_parks_the_cause_and_sends_one_message() -> None:
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.inmemory_adapters import (
        InMemoryParkNotice,
    )

    r = rig((item(),), record={CAUSE: RECENT})
    notice = InMemoryParkNotice()
    r.handler._notices = notice
    r.live.stopped_blockers = {
        CAUSE: "blocked: needs OPERATOR-CONSENT for `HOST_ENV_FILE` at 14:41Z"
    }
    first = _pass(r)
    assert first.lanes == ()
    assert [p.names for p in first.parked] == [("HOST_ENV_FILE", "OPERATOR-CONSENT")]
    assert len(notice.sent) == 1
    assert f"{CAUSE}#parked" in r.record.record
    r.record.record[CAUSE] = RECENT
    second = _pass(r)
    assert second.lanes == ()
    assert second.parked == ()
    assert len(notice.sent) == 1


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


def _text(name: str) -> str:
    return f"TERMINAL outcome=blocked needs {name} from another owner"


def test_three_passes_with_a_new_blocker_each_start_one_lane_and_send_one_message() -> (
    None
):
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect.adapters.inmemory_adapters import (
        InMemoryParkNotice,
    )

    r = rig((item(),), record={CAUSE: RECENT})
    notice = InMemoryParkNotice()
    r.handler._notices = notice
    started = []
    sent_after = []
    for name in ("ALPHA_ONE", "BETA_TWO", "GAMMA_THREE"):
        r.live.stopped_blockers = {CAUSE: _text(name)}
        started.append(sum(1 for x in _pass(r).lanes if x.started))
        sent_after.append(len(notice.sent))
    assert started == [1, 0, 0]
    assert sent_after == [0, 1, 1]
    assert f"{CAUSE}#reopened" in r.record.record
    assert r.record.record[CAUSE] == "2026-11-13T16:00:00Z"


def test_a_stored_fingerprint_with_a_lower_case_name_equals_itself() -> None:
    from omnimarket.nodes.node_host_drift_owner_dispatch_effect.handlers.handler_host_drift_owner_dispatch import (
        blocker_fingerprint,
    )

    text = "blocked on `host_env` placement"
    stored = blocker_fingerprint(CAUSE, text)
    assert "host_env" in stored
    r = rig((item(),), record={CAUSE: RECENT, BLOCKER_KEY: stored})
    r.live.stopped_blockers = {CAUSE: text}
    again = _pass(r)
    assert again.lanes == ()
    assert [s.reason for s in again.skipped] == ["already-dispatched"]


def test_a_reopen_starts_a_lane_again_once_the_window_has_elapsed() -> None:
    from datetime import timedelta

    from .support import NOW

    r = rig((item(),), record={CAUSE: RECENT})
    r.live.stopped_blockers = {CAUSE: _text("ALPHA_ONE")}
    assert [x.started for x in _pass(r).lanes] == [True]
    r.live.stopped_blockers = {CAUSE: _text("BETA_TWO")}
    assert _pass(r).lanes == ()
    later = NOW + timedelta(hours=25)
    r.handler._clock = lambda: later
    r.live.stopped_blockers = {CAUSE: _text("GAMMA_THREE")}
    assert [x.started for x in _pass(r).lanes] == [True]
