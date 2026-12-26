# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A job whose only remaining step is not a job's is not sent a second time (OMN-28209 AC11).

The rows are shapes of endings lanes wrote on 2026-12-25 and 2026-12-26, cut to the words the reader uses. Each case is the
lane's own TERMINAL and, where the runner wrote one after it, the runner's.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    CRASH_TEXT,
    _claim,
    _ledger_row,
    _plan_after,
    _row_of,
    _state,
)

pytestmark = pytest.mark.unit

_RUNNER = "remote lane ended status=done engine_rc=0; host closeout: removed"


def _ended(*endings: tuple[str, str]) -> list[dict[str, str]]:
    """The line's CLAIM and each TERMINAL of its job, in order, each as (cells, closing text)."""
    now = datetime.now(UTC)
    return [
        _claim(now - timedelta(minutes=50)),
        *(
            _ledger_row(
                "TERMINAL", "q-a", now - timedelta(minutes=40 - at), cells, text
            )
            for at, (cells, text) in enumerate(endings)
        ),
    ]


HELD = {
    "open-as-a-draft": (
        (
            "outcome=partial | rsd-check=READY",
            "omnimarket#9105 is open as a draft and not handed off: the draft message applies",
        ),
        (
            "outcome=partial | reason=omnimarket#9105 is a draft and not handed off; the orchestrator decides "
            "whether to mark it ready",
            _RUNNER,
        ),
    ),
    "draft-not-handed-to-landing": (
        (
            "outcome=partial | rsd-check=READY",
            "PR open and draft, not handed to landing; needs a ready flip then pr-handoff --needs land.",
        ),
    ),
    "not-handed-off-because-draft": (
        (
            "outcome=partial | rsd-check=READY",
            "pushed, lab-proven for AC2, not handed off because the PR is a draft again",
        ),
    ),
    "stays-draft-under-the-limit": (
        (
            "outcome=partial | rsd-check=READY",
            "branch pushed, PR stays draft under the ready limit and is not handed off",
        ),
    ),
    "draft-left-unready": (
        ("outcome=partial | rsd-check=READY", "draft left unready per brief"),
        (
            "outcome=partial | left=PR omnimarket#9119 is still a draft; to land it, mark it ready",
            _RUNNER,
        ),
    ),
    "left-draft-not-on-the-ready-list": (
        (
            "outcome=partial | rsd-check=READY",
            "red fixed and pushed, PR left draft and not handed to landing because it is not on the ready list",
        ),
    ),
    "draft-so-not-readied": (
        (
            "outcome=partial",
            "red fixed and pushed, CI pending; PR is draft so not readied or handed off",
        ),
    ),
    "do-not-re-dispatch": (
        (
            "outcome=partial",
            "No code change. Next step: mark ready and hand off; do not re-dispatch before that.",
        ),
    ),
    "do-not-redispatch-while-draft": (
        (
            "outcome=partial",
            "Lab comment posted; left: ready flip; do not redispatch while draft",
        ),
    ),
    "do-not-re-dispatch-beside-unrun-test": (
        (
            "outcome=partial",
            "lab test unit not run, placement refused twice; do not re-dispatch before the draft order lifts",
        ),
    ),
    "said-by-the-lane-and-not-by-the-runner": (
        (
            "outcome=partial",
            "PR stays draft under the ready limit, not handed off",
        ),
        ("outcome=partial", _RUNNER),
    ),
}


@pytest.mark.parametrize("endings", HELD.values(), ids=HELD.keys())
def test_held_draft_not_resent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    endings: tuple[tuple[str, str], ...],
) -> None:
    plan, store = _plan_after(tmp_path, capsys, _ended(*endings))

    assert "q-a" not in plan.take
    assert (plan.never_started, plan.gave_up) == ((), ())
    assert _state(store) == "done"


SENT = {
    # The first run of each line whose second run finished work.
    "draft-open-with-install-left": (
        (
            "outcome=partial",
            "Draft PR open; install and lab re-run at this head not completed",
        ),
        (
            "outcome=partial | left=install the branch on the lab and watch the step run, re-run the tests, "
            "and review before readying.",
            _RUNNER,
        ),
    ),
    "pr-not-yet-opened": (
        (
            "outcome=partial | rsd-check=READY",
            "pr-create timed out twice with no PR in watcher state; open it, then hand off.",
        ),
    ),
    # Work of the job's own is left beside a held draft.
    "draft-with-work-left": (
        (
            "outcome=partial | blocker=lane-time-box | rsd-check=CANNOT-CHECK",
            "omnimarket#9112 is a draft and not handed off; handover check not rerun; not installed",
        ),
    ),
    "draft-and-criterion-not-ready": (
        (
            "outcome=partial | rsd-check=NOT-READY",
            "draft omnimarket#9130 opened, not handed off; AC4 open",
        ),
    ),
    "draft-with-a-commit-and-a-proof-left": (
        (
            "outcome=partial",
            "Draft PR open, not handed off. Left: commit the proof-command fix, prove the new head, mark ready.",
        ),
    ),
    "draft-with-a-red-test": (
        (
            "outcome=partial",
            "stays draft, not handed off. Open: one node test is red, its fix saved as a patch",
        ),
    ),
    "draft-with-tests-not-run": (
        (
            "outcome=partial",
            "Draft PR left as a draft, not handed off. Join refused, so the change tests were not run.",
        ),
    ),
    "draft-with-a-step-after-another-change": (
        (
            "outcome=partial",
            "Draft PR open and not handed off. After the other change lands: update the branch, add the hook, mark ready.",
        ),
    ),
    "crashed": (("outcome=failed", CRASH_TEXT),),
    "crash-row-that-mentions-a-held-draft": (
        ("friction=none", f"{CRASH_TEXT}; the PR is a draft and not handed off"),
    ),
    "hook-blocked-with-saved-work": (
        (
            "outcome=blocked | blocker=HOOK-PREFLIGHT BLOCKED hook=yamlfmt",
            "the PR is a draft, not handed off; staged change saved as q-a.patch",
        ),
    ),
}


@pytest.mark.parametrize("endings", SENT.values(), ids=SENT.keys())
def test_held_draft_not_resent_leaves_unfinished_work_sent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    endings: tuple[tuple[str, str], ...],
) -> None:
    plan, store = _plan_after(tmp_path, capsys, _ended(*endings))

    assert "q-a" in plan.take
    assert _row_of(store, datetime.now(UTC))["restarts"] == 1


def test_held_draft_not_resent_reads_only_the_newest_job(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    rows = [
        _claim(now - timedelta(minutes=55)),
        _ledger_row(
            "TERMINAL",
            "q-a",
            now - timedelta(minutes=50),
            "outcome=partial",
            "PR stays draft, not handed off",
        ),
        _claim(now - timedelta(minutes=45)),
        _ledger_row(
            "TERMINAL",
            "q-a",
            now - timedelta(minutes=40),
            "outcome=partial",
            "ran out of turns",
        ),
    ]

    plan, _ = _plan_after(tmp_path, capsys, rows)

    assert "q-a" in plan.take
