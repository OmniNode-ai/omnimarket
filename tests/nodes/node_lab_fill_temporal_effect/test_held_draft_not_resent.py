# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A job whose only remaining step is not a job's is not sent a second time (OMN-28209 AC11).

The rows are shapes of endings lanes wrote on 2026-12-25 and 2026-12-26, cut to the words the reader uses. Each case is the
lane's own TERMINAL and, where the runner wrote one after it, the runner's.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    CRASH_TEXT,
    _claim,
    _ledger_row,
    _plan_after,
    _reader,
    _row_of,
    _run,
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


# A NEW line for a held draft, under a new name: it is not placed while the newest TERMINAL naming its change says
# nothing left is a job's, and it is placed once the change is ready.

DRAFT_PR = "omnimarket#9105"


def _earlier(*endings: tuple[str, str]) -> list[dict[str, str]]:
    """An earlier job of another line, with its TERMINAL rows in order."""
    now = datetime.now(UTC)
    return [
        _ledger_row("CLAIM", "q-old", now - timedelta(minutes=50), "ticket=OMN-9"),
        *(
            _ledger_row(
                "TERMINAL", "q-old", now - timedelta(minutes=40 - at), cells, text
            )
            for at, (cells, text) in enumerate(endings)
        ),
    ]


def _plan_new_line(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    store: InMemoryFloorStateStore,
    rows: list[dict[str, str]],
    *,
    draft: bool,
    run: str = "run-1",
    kind: str = "",
) -> lane_queue.ModelLaneQueuePlan:
    """The queue-plan verb over a store whose only line, q-new, was never sent and continues DRAFT_PR. The line is
    loaded by the first call."""
    root = ["--registry-root", str(tmp_path)]
    state = tmp_path / ".claude_scratch" / "pr-watcher" / "state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    facts = {"state": "OPEN", "draft": draft}
    state.write_text(json.dumps({"prs": {DRAFT_PR: {"facts": facts}}}))
    if run == "run-1":
        source = tmp_path / "queue.tsv"
        source.write_text(
            f"q-new\tOMN-7\tomnimarket\tlab\t{DRAFT_PR}\tfinish it{kind}\\nticket-criteria: OMN-7\\n"
            "> AC1: c -- falsifier: f\\nproves: AC1\\nRead at: 2026-12-14T19:00:00Z\tsonnet\n"
        )
        settings = tmp_path / "settings.json"
        settings.write_text(
            lane_queue.ModelLaneQueueSettings(
                max_running_lanes=6,
                runner="/runner.py",
                place_flags=("--parent", "p"),
                secret_folder="/folder",
                secret_names=(),
            ).model_dump_json()
        )
        assert _run(["queue-load", "--file", str(source), *root], store, {}) == 0
        assert _run(["queue-settings", "--file", str(settings), *root], store, {}) == 0
    cfg = fill.load_queue_config(str(tmp_path))["lane_rows"]
    environ = {
        cfg["command_env"]: _reader(tmp_path, rows, truncated=False),
        fill.ENV_STEP_KEY: f"{run}/plan",
    }
    capsys.readouterr()
    assert _run(["queue-plan", *root], store, environ) == 0
    return lane_queue.ModelLaneQueuePlan.model_validate_json(capsys.readouterr().out)


NOTHING_LEFT = {
    "blocked-do-not-re-dispatch": (
        (
            f"outcome=blocked | blocker={DRAFT_PR} is a draft and only the orchestrator marks it ready; no job work "
            f"is left | pr={DRAFT_PR}",
            f"do not re-dispatch while {DRAFT_PR} is a draft",
        ),
    ),
    "partial-held-draft": (
        (
            f"outcome=partial | rsd-check=READY | pr={DRAFT_PR}",
            "PR stays draft under the ready limit and is not handed off",
        ),
        ("outcome=partial", _RUNNER),
    ),
    "done-waits-for-the-ready-list": (
        (f"outcome=done | pr={DRAFT_PR}", "done, waits for the ready list"),
    ),
    "change-named-in-the-text": (
        (
            "outcome=partial",
            f"{DRAFT_PR} is open as a draft and not handed off; do not redispatch",
        ),
    ),
}


@pytest.mark.parametrize("endings", NOTHING_LEFT.values(), ids=NOTHING_LEFT.keys())
def test_held_draft_not_resent_under_a_new_name_until_ready(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    endings: tuple[tuple[str, str], ...],
) -> None:
    store = InMemoryFloorStateStore()
    rows = _earlier(*endings)

    held = _plan_new_line(tmp_path, capsys, store, rows, draft=True)

    assert held.take == ()
    assert held.held_draft == ("q-new",)
    assert [(each.lane, DRAFT_PR in each.reason) for each in held.held_no_work] == [
        ("q-new", True)
    ]
    assert held.pending == 1

    ready = _plan_new_line(tmp_path, capsys, store, rows, draft=False, run="run-2")

    assert ready.take == ("q-new",)


WORK_LEFT = {
    "no-row": (),
    "red-check": (
        (
            f"outcome=blocked | rsd-check=NOT-READY | pr={DRAFT_PR}",
            "dod-verify is red; the PR is a draft and not handed off",
        ),
    ),
    "unrun-test": (
        (
            f"outcome=partial | pr={DRAFT_PR}",
            "stays draft, not handed off; the change tests were not run",
        ),
    ),
    "time-limit": (
        (
            f"outcome=partial | blocker=lane-time-box | pr={DRAFT_PR}",
            "draft, not handed off",
        ),
    ),
    "crashed": ((f"friction=none | pr={DRAFT_PR}", f"{CRASH_TEXT}; stays draft"),),
    "hook-blocked-with-saved-work": (
        (
            f"outcome=blocked | blocker=HOOK-PREFLIGHT BLOCKED hook=yamlfmt | pr={DRAFT_PR}",
            "stays draft, not handed off; staged change saved as q-old.patch",
        ),
    ),
    "a-later-row-leaves-work": (
        (
            f"outcome=partial | pr={DRAFT_PR}",
            "stays draft, not handed off",
        ),
        (f"outcome=partial | pr={DRAFT_PR}", "install the branch on the lab"),
    ),
    "row-of-another-change": (
        (
            "outcome=partial | pr=omnimarket#9999",
            f"stays draft, not handed off; do not re-dispatch; cites {DRAFT_PR}",
        ),
    ),
}


@pytest.mark.parametrize("endings", WORK_LEFT.values(), ids=WORK_LEFT.keys())
def test_held_draft_not_resent_places_a_new_line_with_work_left(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    endings: tuple[tuple[str, str], ...],
) -> None:
    store = InMemoryFloorStateStore()

    plan = _plan_new_line(tmp_path, capsys, store, _earlier(*endings), draft=True)

    assert plan.take == ("q-new",)
    assert plan.held_no_work == ()


def test_held_draft_not_resent_places_a_reading_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = InMemoryFloorStateStore()
    rows = _earlier(*NOTHING_LEFT["done-waits-for-the-ready-list"])

    plan = _plan_new_line(
        tmp_path, capsys, store, rows, draft=True, kind="\\nkind: analysis"
    )

    assert plan.take == ("q-new",)


def test_held_draft_not_resent_reads_the_newest_row_of_the_change(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    now = datetime.now(UTC)
    store = InMemoryFloorStateStore()
    rows = [
        *_earlier(*NOTHING_LEFT["done-waits-for-the-ready-list"]),
        _ledger_row(
            "TERMINAL",
            "q-newer",
            now - timedelta(minutes=10),
            f"outcome=partial | pr={DRAFT_PR}",
            "a check is red",
        ),
    ]

    plan = _plan_new_line(tmp_path, capsys, store, rows, draft=True)

    assert plan.take == ("q-new",)
