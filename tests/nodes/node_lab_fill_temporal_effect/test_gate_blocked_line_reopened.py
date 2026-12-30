# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane blocked by a commit hook or gate that saved its work is sent again once; one blocked on a person is not (OMN-22934)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    lane_queue,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _claim,
    _document_of,
    _ledger_row,
    _plan_after,
    _row_of,
    _state,
)

pytestmark = pytest.mark.unit

# The shapes of TERMINAL rows lanes wrote on 2026-12-22, cut to the cells the reader uses.
PREFLIGHT_PATCH = (
    "outcome=blocked | arm=control",
    "hook-preflight BLOCKED check-hardcoded-model-config-compute rounds-exhausted; no commit, push or PR; "
    "patch and report: .claude_scratch/reports/q-a-blocked.patch",
)
BLOCKER_CELL_PATCH = (
    "outcome=blocked | blocker=HOOK-PREFLIGHT BLOCKED hook=yamlfmt reason=rounds-exhausted",
    "No commit, push or PR. The fix is staged and saved as .claude_scratch/reports/q-a.patch on h1",
)
GATE_KEPT_WORKTREE = (
    "outcome=blocked | blocker=handler-di-gate refuses cli/delegate_lane.py:119; no commit, push or PR"
    " | worktree=kept:omni_worktrees/q-a/omnibase_infra:uncommitted patch",
    "a fix patch is saved beside the report",
)
STAGED_KEPT_WORKTREE = (
    "outcome=blocked | blocker=hook-preflight BLOCKED hook=check-shape-gate-independence; no commit"
    " | worktree=kept:omni_worktrees/q-a/omnibase_infra:staged change not committed",
    "",
)


def _ended(cells: str, text: str) -> list[dict[str, str]]:
    now = datetime.now(UTC)
    return [
        _claim(now - timedelta(minutes=50)),
        _ledger_row("TERMINAL", "q-a", now - timedelta(minutes=40), cells, text),
    ]


@pytest.mark.parametrize(
    ("cells", "text", "blocker"),
    [
        (*PREFLIGHT_PATCH, "check-hardcoded-model-config-compute"),
        (*BLOCKER_CELL_PATCH, "hook=yamlfmt"),
        (*GATE_KEPT_WORKTREE, "handler-di-gate refuses"),
        (*STAGED_KEPT_WORKTREE, "check-shape-gate-independence"),
    ],
)
def test_a_gate_blocked_lane_with_saved_work_is_sent_again_with_its_block(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cells: str,
    text: str,
    blocker: str,
) -> None:
    rows = _ended(cells, text)
    plan, store = _plan_after(tmp_path, capsys, rows, sibling_waits=False)

    assert "q-a" in plan.take
    assert plan.never_started == ("q-a",)
    row = _row_of(store, datetime.now(UTC))
    # The re-send is counted once, when it is launched.
    assert (row["restarts"], row["second"]["charge"]) == (0, {"restarts": 1})
    brief = _document_of(store).brief
    assert brief.splitlines().count("addresses-block=q-a") == 1
    assert blocker in brief
    assert rows[1]["raw_row"] in brief


@pytest.mark.parametrize(
    ("cells", "text"),
    [
        (
            "outcome=blocked | friction=public-repo-hygiene refuses the widened baseline"
            " | worktree=kept:omni_worktrees/q-a/omnibase_infra:staged-uncommitted-change",
            "staged patch at .onex_state/q-a/staged.patch; needs a decision: hygiene gate judges baseline path fields",
        ),
        (
            "outcome=blocked | blocker=clearing the hook needs an OPERATOR-CONSENT naming the host",
            "patch saved at .claude_scratch/reports/q-a.patch",
        ),
        (
            "outcome=blocked | blocker=AC1 edit is refused by overlay gate (RULING 2026-12-10T12:18:31Z)"
            " | worktree=kept:omni_worktrees/q-a/omnibase_infra:host-closeout",
            "",
        ),
        (
            "outcome=blocked | blocker=manifest gate and two tests disagree, needs-a-decision"
            " | worktree=kept:omni_worktrees/q-a/infra:open-pull-request",
            "",
        ),
        # A gate block that saved nothing has nothing to resume from.
        (
            "outcome=blocked | blocker=HOOK-PREFLIGHT BLOCKED hook=yamlfmt | worktree=none",
            "No commit, push or PR.",
        ),
        # Saved work, but no hook or gate stopped it.
        (
            "outcome=blocked | blocker=runtime image strips the plugin; the gateway is absent"
            " | worktree=kept:omni_worktrees/q-a/omnimarket:patch",
            "",
        ),
    ],
)
def test_a_lane_blocked_on_a_person_or_with_nothing_to_resume_stays_ended(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], cells: str, text: str
) -> None:
    plan, store = _plan_after(tmp_path, capsys, _ended(cells, text))

    assert "q-a" not in plan.take
    assert (plan.never_started, plan.gave_up) == ((), ())
    assert _state(store) == "done"


def test_a_gate_blocked_lane_already_sent_again_is_not_sent_a_third_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plan, store = _plan_after(tmp_path, capsys, _ended(*PREFLIGHT_PATCH), restarts=1)

    assert "q-a" not in plan.take
    assert plan.gave_up == ("q-a",)
    assert _row_of(store, datetime.now(UTC))["reason"] == "ended-blocked after 2 sends"


def test_a_brief_that_already_names_the_block_gets_no_second_copy() -> None:
    note = fill._end_note(_ended(*PREFLIGHT_PATCH)[1])
    base = "fix a\naddresses-block=q-a"

    once = lane_queue.end_brief(base, note)
    twice = lane_queue.end_brief(once, note)

    assert once == twice
    assert twice.splitlines().count("addresses-block=q-a") == 1
