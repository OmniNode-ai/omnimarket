# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stale CI Summary and pending-required rules of the landing controller (ported from its tests).

FRICTION 2026-10-05T16:27:13Z measured the waste: PRs armed with only ``CI Summary`` red after sibling runs were
cancelled or skipped, which a failed-jobs rerun of the CI run landed within 4 to 25 minutes; a skipped matrix row
whose name was never expanded, which only a fresh head clears; and a worker sent to a PR whose required ``CI Summary``
was still running. A real red beside the summary still goes to a worker (the negative controls).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_pr_lifecycle_triage_compute as node_pkg
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_classify_stale_summary import (
    INCIDENT_MIN_RUNS,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_list_pending_required import (
    load_pending_required_policy,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_next_stale_step import (
    MAX_STALE_REFRESHES,
)
from tests.unit.nodes.node_pr_lifecycle_triage_compute import (
    landing_rules_adapter as lf,
)

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_pkg.__file__).parent

HEAD = "a" * 40
T = "2026-10-05T15:00:00Z"
MATRIX = (
    "Tests (Split ${{ matrix.split }}/${{ needs.detect-changes.outputs.split_count }})"
)


def _row(
    name: str, conclusion: str, status: str = "completed", at: str = T
) -> list[str]:
    return [name, status, conclusion, at]


def _ci(
    red: list[str],
    rows: list[list[str]],
    head: str = HEAD,
    pending: list[str] | None = None,
) -> dict[str, Any]:
    return {"sha": head, "red": red, "runs": rows, "pending": pending or []}


GREEN = [
    _row("Lint", "success"),
    _row("Tests (Split 1/4)", "success"),
    _row("Docs-Only Marker", "skipped"),
]


# ------------------------------------------------------------------------- class 1: stale summary


def test_a_summary_red_after_a_cancelled_sibling_is_a_rerun() -> None:
    """omnimarket#3424: CI Summary red, dep-health / scan cancelled, everything else green."""
    ci = _ci(
        ["CI Summary"],
        [*GREEN, _row("dep-health / scan", "cancelled"), _row("CI Summary", "failure")],
    )
    assert lf.stale_summary_of(ci, HEAD) == "rerun"


def test_a_cancelled_sibling_named_red_beside_the_summary_is_still_a_rerun() -> None:
    ci = _ci(
        ["CI Summary", "validate"],
        [*GREEN, _row("validate", "cancelled"), _row("CI Summary", "failure")],
    )
    assert lf.stale_summary_of(ci, HEAD) == "rerun"


def test_a_skipped_matrix_row_with_an_unexpanded_name_needs_a_fresh_head() -> None:
    """omnibase_infra#4576: the skipped matrix row clears only on a new head (update-branch)."""
    ci = _ci(
        ["CI Summary"], [*GREEN, _row(MATRIX, "skipped"), _row("CI Summary", "failure")]
    )
    assert lf.stale_summary_of(ci, HEAD) == "refresh"


def _incident_rows(n: int, conclusion: str = "cancelled") -> list[list[str]]:
    return [_row(f"Tests (Split {i}/{n})", conclusion) for i in range(n)]


def test_dozens_of_cancelled_runs_are_a_refresh_first_head() -> None:
    """A provider incident cancelled the head's runs; one rerun can land inside it, a fresh head clears it."""
    n = INCIDENT_MIN_RUNS
    ci = _ci(
        ["CI Summary"], [*GREEN, *_incident_rows(n), _row("CI Summary", "failure")]
    )
    assert lf.stale_summary_of(ci, HEAD) == "refresh_first"
    few = _ci(
        ["CI Summary"], [*GREEN, *_incident_rows(n - 1), _row("CI Summary", "failure")]
    )
    assert (
        lf.stale_summary_of(few, HEAD) == "rerun"
    )  # negative control: a few cancelled keep the one rerun


def test_no_runner_jobs_count_with_the_cancelled_ones_only_in_an_incident() -> None:
    n = INCIDENT_MIN_RUNS
    rows = [
        *GREEN,
        *_incident_rows(n - 2),
        _row("Lint (a)", "startup_failure"),
        _row("Lint (b)", "startup_failure"),
        _row("CI Summary", "failure"),
    ]
    ci = _ci(["CI Summary", "Lint (a)", "Lint (b)"], rows)
    assert lf.stale_summary_of(ci, HEAD) == "refresh_first"
    # negative control: below the incident size a no-runner failure is a real red for a worker
    ci = _ci(
        ["CI Summary", "Lint (a)"],
        [*GREEN, _row("Lint (a)", "startup_failure"), _row("CI Summary", "failure")],
    )
    assert lf.stale_summary_of(ci, HEAD) is None


def test_the_summarys_own_no_runner_copy_counts_toward_the_incident_size() -> None:
    n = INCIDENT_MIN_RUNS
    rows = [
        *GREEN,
        *_incident_rows(n - 1, "startup_failure"),
        _row("CI Summary", "startup_failure"),
    ]
    ci = _ci(
        ["CI Summary", *(r[0] for r in _incident_rows(n - 1, "startup_failure"))], rows
    )
    assert lf.stale_summary_of(ci, HEAD) == "refresh_first"


def test_the_refresh_first_ladder_spends_the_update_branch_before_the_rerun() -> None:
    assert lf.stale_step("refresh_first", None, HEAD) == "update_branch"
    mem = lf.stale_memory_next(None, HEAD, "update_branch", now=T)
    assert (
        lf.stale_step("refresh_first", mem, HEAD) == "rerun"
    )  # same head still stale: the one rerun
    mem = lf.stale_memory_next(mem, HEAD, "rerun", now=T)
    assert lf.stale_step("refresh_first", mem, HEAD) is None
    # the PR's refresh cap is the existing one; spent, the head still has its one rerun
    spent = {"heads": {}, "refreshes": MAX_STALE_REFRESHES, "at": T}
    assert lf.stale_step("refresh_first", spent, "b" * 40) == "rerun"
    assert (
        lf.stale_step(
            "refresh_first",
            lf.stale_memory_next(spent, "b" * 40, "rerun", now=T),
            "b" * 40,
        )
        is None
    )


def test_a_real_red_beside_the_summary_is_not_stale() -> None:
    """Negative control: a failed shard is the PR's own red and goes to a worker."""
    rows = [
        *GREEN,
        _row("Tests (Split 2/4)", "failure"),
        _row("dep-health / scan", "cancelled"),
        _row("CI Summary", "failure"),
    ]
    assert (
        lf.stale_summary_of(_ci(["CI Summary", "Tests (Split 2/4)"], rows), HEAD)
        is None
    )
    # a failed check the watcher did not list as red is still a real red
    assert lf.stale_summary_of(_ci(["CI Summary"], rows), HEAD) is None


def test_a_summary_red_with_nothing_cancelled_or_skipped_is_its_own_red() -> None:
    rows = [_row("Lint", "success"), _row("CI Summary", "failure")]
    assert lf.stale_summary_of(_ci(["CI Summary"], rows), HEAD) is None


def test_a_red_that_is_not_the_summary_or_was_read_at_another_head_is_not_stale() -> (
    None
):
    rows = [*GREEN, _row("Receipt Gate", "cancelled"), _row("CI Summary", "failure")]
    assert (
        lf.stale_summary_of(_ci(["Receipt Gate"], rows), HEAD) is None
    )  # no summary red
    assert lf.stale_summary_of(_ci(["CI Summary"], rows, head="b" * 40), HEAD) is None
    # a red name with no run row (a commit status) is not provably stale
    assert lf.stale_summary_of(_ci(["CI Summary", "deploy-gate"], rows), HEAD) is None


def test_anything_still_running_is_not_stale_yet() -> None:
    rows = [
        *GREEN,
        _row("dep-health / scan", "", status="in_progress"),
        _row("CI Summary", "failure"),
    ]
    assert lf.stale_summary_of(_ci(["CI Summary"], rows), HEAD) is None
    rows = [
        *GREEN,
        _row("dep-health / scan", "cancelled"),
        _row("CI Summary", "failure"),
    ]
    assert (
        lf.stale_summary_of(_ci(["CI Summary"], rows, pending=["CodeQL"]), HEAD) is None
    )


def test_only_the_newest_copy_of_a_check_counts() -> None:
    rows = [
        *GREEN,
        _row("Lint", "failure", at="2026-10-05T14:00:00Z"),
        _row("dep-health / scan", "cancelled"),
        _row("CI Summary", "failure"),
    ]
    assert lf.stale_summary_of(_ci(["CI Summary"], rows), HEAD) == "rerun"


def test_the_stale_ladder_is_one_rerun_then_one_refresh_then_the_decision() -> None:
    assert lf.stale_step("rerun", None, HEAD) == "rerun"
    mem = lf.stale_memory_next(None, HEAD, "rerun", now=T)
    assert lf.stale_step("rerun", mem, HEAD) == "update_branch"
    mem = lf.stale_memory_next(mem, HEAD, "update_branch", now=T)
    assert lf.stale_step("rerun", mem, HEAD) is None  # a worker next
    # the matrix case starts at the refresh
    assert lf.stale_step("refresh", None, HEAD) == "update_branch"
    # a new head starts the per-head ladder again, but refreshes are counted per PR
    mem2 = lf.stale_memory_next(mem, "b" * 40, "rerun", now=T)
    assert lf.stale_step("rerun", mem2, "b" * 40) == "update_branch"
    mem2 = lf.stale_memory_next(mem2, "b" * 40, "update_branch", now=T)
    assert mem2["refreshes"] == MAX_STALE_REFRESHES
    # the PR's refreshes spent: a refresh head gets its one rerun, then the decision (omnibase_infra#4745)
    assert lf.stale_step("refresh", mem2, "c" * 40) == "rerun"
    mem3 = lf.stale_memory_next(mem2, "c" * 40, "rerun", now=T)
    assert lf.stale_step("refresh", mem3, "c" * 40) is None


def test_a_refresh_head_the_update_branch_left_unchanged_gets_its_one_rerun() -> None:
    """omnibase_infra#4745: the update-branch is spent at this head (or the PR's refreshes are), so one rerun."""
    mem = lf.stale_memory_next(None, HEAD, "update_branch", now="2026-10-09T08:00:00Z")
    assert lf.stale_step("refresh", mem, HEAD) == "rerun"
    mem = lf.stale_memory_next(mem, HEAD, "rerun", now="2026-10-09T08:01:00Z")
    assert lf.stale_step("refresh", mem, HEAD) is None
    spent = {"heads": {}, "refreshes": MAX_STALE_REFRESHES}
    assert lf.stale_step("refresh", spent, HEAD) == "rerun"


# ------------------------------------------------------------------------------- class 3: pending


def test_a_pending_required_context_holds_the_worker() -> None:
    ci = _ci(
        [],
        [_row("CI Summary", "", status="in_progress", at="2026-10-05T14:30:00Z")],
        pending=["CI Summary"],
    )
    assert lf.pending_required_of(ci, HEAD, ["CI Summary"], now=T) == ["CI Summary"]


def test_a_pending_check_that_is_not_required_holds_nothing() -> None:
    ci = _ci(
        [],
        [_row("CodeQL", "", status="queued", at="2026-10-05T14:59:00Z")],
        pending=["CodeQL"],
    )
    assert lf.pending_required_of(ci, HEAD, ["CI Summary"], now=T) == []


def test_an_unread_required_set_fails_closed_on_any_pending_check() -> None:
    ci = _ci(
        [],
        [_row("CodeQL", "", status="queued", at="2026-10-05T14:59:00Z")],
        pending=["CodeQL"],
    )
    assert lf.pending_required_of(ci, HEAD, None, now=T) == ["CodeQL"]


def test_a_stuck_pending_context_stops_holding_the_worker() -> None:
    ci = _ci(
        [],
        [_row("CI Summary", "", status="queued", at="2026-10-05T11:00:00Z")],
        pending=["CI Summary"],
    )
    assert lf.pending_required_of(ci, HEAD, ["CI Summary"], now=T) == []
    assert (
        lf.pending_required_of(ci, "b" * 40, ["CI Summary"], now=T) == []
    )  # another head: unknown


def _stampless(since: str, rows: list[list[str]] | None = None) -> dict[str, Any]:
    """A red head with one failed context and one queued context that has no start stamp."""
    queued = [_row("CI Summary", "", status="queued", at="")] if rows is None else rows
    ci = _ci(["Lint"], [_row("Lint", "failure"), *queued], pending=["CI Summary"])
    ci["last_red_completed_at"] = since
    return ci


def test_a_queued_context_with_no_stamp_is_aged_from_the_failed_run() -> None:
    required = ["Lint", "CI Summary"]
    ci = _stampless("2026-10-05T14:29:00Z")
    assert lf.pending_required_of(ci, HEAD, required, now=T) == []
    assert lf.pending_required_of(ci, HEAD, None, now=T) == []
    ci = _stampless("2026-10-05T14:31:00Z")
    assert lf.pending_required_of(ci, HEAD, required, now=T) == ["CI Summary"]


def test_a_context_named_pending_with_no_run_row_is_aged_from_the_failed_run() -> None:
    ci = _stampless("2026-10-05T14:29:00Z", rows=[])
    assert lf.pending_required_of(ci, HEAD, ["CI Summary"], now=T) == []


def test_a_stamped_context_past_the_bound_holds_nothing() -> None:
    row = _row("CI Summary", "", status="queued", at="2026-10-05T14:29:00Z")
    ci = _ci([], [row], pending=["CI Summary"])
    assert lf.pending_required_of(ci, HEAD, None, now=T) == []


def test_a_stampless_context_with_no_failed_run_time_still_holds() -> None:
    ci = _stampless("")
    assert lf.pending_required_of(ci, HEAD, ["CI Summary"], now=T) == ["CI Summary"]


def test_the_bound_is_the_contracts_pending_required_setting() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    assert contract["pending_required"]["pending_bound_minutes"] == 30
    assert (
        load_pending_required_policy().summed_checks
        == contract["pending_required"]["summed_checks"]
    )


@pytest.mark.parametrize(
    ("declared", "missing"),
    [
        ('  summed_checks: {"a": "b"}\n', "bound_minutes"),
        ('  bound_minutes: 90\n  summed_checks: {"a": "b"}\n', "pending_bound_minutes"),
        ("  bound_minutes: 90\n  pending_bound_minutes: 30\n", "summed_checks"),
    ],
)
def test_a_contract_without_a_pending_required_setting_is_refused(
    declared: str, missing: str
) -> None:
    with pytest.raises(ValueError, match=f"declares no pending_required.{missing}"):
        load_pending_required_policy("pending_required:\n" + declared)


# ------------------------------------------------------------- class 4: a summary with a newer run going (OMN-19998)
#
# Marking a draft ready starts a new CI run at the same head. The draft run's ``CI Summary`` and ``lint`` stay red
# until the new run reaches them, and each such head was given a worker that found nothing to repair
# (omnimarket#9298, #9352, #9443 and #9445 got two each in one hour and merged without a repair).

RED_AT = "2026-10-05T14:40:00Z"
LATER = "2026-10-05T14:50:00Z"
SPLIT = "Tests (Split 1/12)"
GROUP = "lint-group-6"
REQUIRED = ["CI Summary", "lint"]
OLD_RUN = "52099481096"
NEW_RUN = "52187761829"


def _rerun_ci(
    red: list[str],
    going: list[tuple[str, str]],
    at: str = RED_AT,
    rows: list[list[str]] | None = None,
    red_run: str = OLD_RUN,
    run: str = NEW_RUN,
) -> dict[str, Any]:
    """A watcher record: ``red`` ended at ``at`` in ``red_run``; ``going`` are ``(name, started)`` checks still
    running in ``run``, a queued one with no start stamp."""
    ci = _ci(
        red,
        [
            *(_row(n, "failure", at=at) for n in red),
            *(_row(n, "", status="in_progress", at=s) for n, s in going),
            *(rows or []),
        ],
        pending=[n for n, _ in going],
    )
    ci["red_facts"] = [[n, "failure", red_run, at] for n in red]
    ci["pending_facts"] = [[n, run] for n, _ in going]
    return ci


def _held(
    ci: dict[str, Any], required: list[str] | None = REQUIRED, now: str = T
) -> list[str]:
    return lf.pending_required_of(ci, HEAD, required, now=now)


@pytest.mark.parametrize("required", [REQUIRED, None])
def test_the_old_reds_of_a_head_with_a_newer_run_going_are_still_being_decided(
    required: list[str] | None,
) -> None:
    ci = _rerun_ci(["CI Summary", "lint"], going=[(GROUP, LATER), (SPLIT, LATER)])
    assert {"CI Summary", "lint"} <= set(_held(ci, required))


def test_the_summary_stays_held_after_lint_ended_green() -> None:
    """omnimarket#9445: ``lint`` left the red set and the same head was given a second worker."""
    ci = _rerun_ci(
        ["CI Summary"], going=[(SPLIT, LATER)], rows=[_row("lint", "success")]
    )
    assert _held(ci) == ["CI Summary"]


def test_the_summary_waits_for_a_lint_group_alone() -> None:
    """The later run's splits are not yet listed: a running lint group is enough to hold ``CI Summary``."""
    ci = _rerun_ci(["CI Summary"], going=[(GROUP, LATER)])
    assert _held(ci) == ["CI Summary"]


def test_lint_waits_for_its_own_groups_only() -> None:
    ci = _rerun_ci(["lint"], going=[(SPLIT, LATER)])
    assert _held(ci) == []


@pytest.mark.parametrize("started", ["2026-10-05T13:00:00Z", RED_AT, LATER, ""])
@pytest.mark.parametrize(
    ("failed", "split", "required"),
    [
        pytest.param("Type Check", "Tests (Split 5/40)", ["CI Summary"], id="infra"),
        pytest.param(
            "Pyright Type Checking",
            "Tests (Split 12/20)",
            ["CI Naming Convention", "CI Summary"],
            id="core",
        ),
        pytest.param(
            "Hook Log Path Lint",
            "Tests (Split 3/8)",
            ["Agent Contract Validation", "CI Summary"],
            id="claude",
        ),
        pytest.param("Lint", SPLIT, None, id="unread-required-set"),
    ],
)
def test_the_only_runs_truly_red_summary_is_never_held(
    failed: str, split: str, required: list[str] | None, started: str
) -> None:
    """omnibase_infra, omnibase_core and omniclaude: ``CI Summary`` polls and ends at the first red gate, while
    splits of the same run are queued, running, or start only after it."""
    ci = _rerun_ci([failed, "CI Summary"], going=[(split, started)], run=OLD_RUN)
    assert "CI Summary" not in _held(ci, required)


@pytest.mark.parametrize(
    ("red_run", "run"),
    [("", NEW_RUN), (OLD_RUN, ""), ("", ""), (NEW_RUN, OLD_RUN), ("99", "100")],
)
def test_only_a_known_later_run_holds_the_summary(red_run: str, run: str) -> None:
    """A check of an unknown or an earlier run proves nothing; ids are compared as numbers."""
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, LATER)], red_run=red_run, run=run)
    assert _held(ci) == (["CI Summary"] if red_run == "99" else [])


@pytest.mark.parametrize("missing", ["red_facts", "pending_facts"])
def test_a_record_without_run_ids_holds_no_red(missing: str) -> None:
    """A watcher from before the field: the head is judged as it was before this rule."""
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, LATER)])
    del ci[missing]
    assert _held(ci) == []


def test_a_newer_run_counts_from_its_start_not_from_the_old_summarys_end() -> None:
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, "2026-10-05T14:35:00Z")])
    assert _held(ci) == ["CI Summary"]


def test_a_later_run_split_running_40_minutes_still_holds_the_old_summary() -> None:
    """A split runs longer than an ordinary check may stay pending: the newer-run hold has its own bound."""
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, LATER)])
    assert _held(ci, now="2026-10-05T15:30:00Z") == ["CI Summary"]


def test_an_ordinary_pending_context_running_40_minutes_holds_nothing() -> None:
    row = _row("CI Summary", "", status="in_progress", at=LATER)
    ci = _ci([], [row], pending=["CI Summary"])
    assert _held(ci, now="2026-10-05T15:30:00Z") == []


def test_the_newer_run_bound_is_the_time_limit_of_the_test_split_job() -> None:
    workflow = yaml.safe_load(
        (Path(__file__).parents[4] / ".github/workflows/ci.yml").read_text()
    )
    limits = [
        job["timeout-minutes"]
        for job in workflow["jobs"].values()
        if str(job.get("name", "")).startswith("Tests (Split ")
    ]
    assert limits == [load_pending_required_policy().bound_minutes]


def test_an_old_summary_is_held_no_longer_than_the_newer_run_bound() -> None:
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, LATER)])
    assert _held(ci, now="2026-10-05T16:20:00Z") == ["CI Summary"]
    assert _held(ci, now="2026-10-05T16:20:01Z") == []


@pytest.mark.parametrize("last_red", ["", LATER])
def test_a_queued_check_is_aged_from_the_end_of_the_summary_it_would_replace(
    last_red: str,
) -> None:
    """No start stamp, and the record's newest red time is another check's or absent."""
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, "")])
    ci["last_red_completed_at"] = last_red
    assert _held(ci, now="2026-10-05T16:10:00Z") == ["CI Summary"]
    assert _held(ci, now="2026-10-05T16:10:01Z") == []


def test_a_red_with_no_end_time_holds_nothing() -> None:
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, "")], at="")
    assert _held(ci) == []


@pytest.mark.parametrize("name", ["CI Summary", "lint"])
def test_another_workflows_check_holds_no_red(name: str) -> None:
    """``Repo Evidence Dependency`` and ``detect-changes`` are job names that several workflows share."""
    ci = _rerun_ci(
        [name],
        going=[
            ("Repo Evidence Dependency", LATER),
            ("detect-changes", LATER),
            ("CodeQL", LATER),
        ],
        rows=[_row("dep-health / scan", "cancelled", at=RED_AT)],
    )
    assert _held(ci) == []


def test_a_truly_red_required_check_beside_the_old_summary_still_counts() -> None:
    """The newer run's own split failed while its siblings run: nothing is added for either red."""
    ci = _rerun_ci(["CI Summary", "Tests (Split 3/12)"], going=[(SPLIT, LATER)])
    assert _held(ci, ["CI Summary", "Tests (Split 3/12)"]) == []


@pytest.mark.parametrize("red", ["lint", "ci"])
def test_a_red_that_is_not_required_holds_nothing(red: str) -> None:
    ci = _rerun_ci([red], going=[(GROUP, LATER), (SPLIT, LATER)])
    assert _held(ci, ["CI Summary"]) == []


def test_a_red_that_is_not_required_does_not_free_the_old_summary() -> None:
    ci = _rerun_ci(["CI Summary", "Hostile Review"], going=[(SPLIT, LATER)])
    assert _held(ci, ["CI Summary"]) == ["CI Summary"]


def test_a_short_run_id_row_is_not_read() -> None:
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, LATER)])
    ci["red_facts"].append(["CI Summary", "failure"])
    ci["pending_facts"].append([SPLIT])
    assert _held(ci) == ["CI Summary"]


def test_an_old_red_at_another_head_holds_nothing() -> None:
    ci = _rerun_ci(["CI Summary"], going=[(SPLIT, LATER)])
    assert lf.pending_required_of(ci, "b" * 40, REQUIRED, now=T) == []


def test_the_summed_checks_are_job_names_of_one_pull_request_workflow() -> None:
    """A pattern that matched a second workflow's job would let that workflow's run stand for a newer CI run."""
    workflows = Path(__file__).resolve().parents[4] / ".github" / "workflows"
    used: dict[str, set[str]] = {}
    for path in workflows.glob("*.yml"):
        doc = yaml.safe_load(path.read_text())
        if "pull_request" not in str(doc.get(True) or doc.get("on")):
            continue
        for key, job in doc["jobs"].items():
            used.setdefault(str(job.get("name", key)), set()).add(path.name)
    for pattern in load_pending_required_policy().summed_checks.values():
        matched = {n: f for n, f in used.items() if re.search(pattern, n)}
        assert matched
        assert set().union(*matched.values()) == {"ci.yml"}


def test_later_split_from_9573_outlives_the_ordinary_pending_bound() -> None:
    ci = _rerun_ci(
        ["CI Summary"],
        going=[("Tests (Split 1/18)", "2026-12-30T01:03:16Z")],
        at="2026-12-30T00:41:28Z",
        red_run="52647831472",
        run="52650470190",
    )
    assert _held(ci, now="2026-12-30T01:40:04Z") == ["CI Summary"]


@pytest.mark.parametrize("required", [REQUIRED, None])
def test_later_summary_from_9675_holds_until_its_own_bound(
    required: list[str] | None,
) -> None:
    """Only the new summary is still running at the dispatch tick, ten seconds into the job."""
    ci = _rerun_ci(
        ["CI Summary"],
        going=[("CI Summary", "2026-12-30T01:44:57Z")],
        at="2026-12-30T00:42:20Z",
    )
    assert _held(ci, required, now="2026-12-30T01:45:07Z") == ["CI Summary"]
    assert _held(ci, required, now="2026-12-30T03:14:57Z") == ["CI Summary"]
    assert _held(ci, required, now="2026-12-30T03:14:58Z") == []


def test_later_summary_pending_fact_without_a_start_row_ages_from_the_red() -> None:
    ci = _rerun_ci(["CI Summary"], going=[])
    ci["pending_facts"] = [["CI Summary", NEW_RUN]] * 2
    assert _held(ci) == ["CI Summary"]
    assert _held(ci, now="2026-10-05T16:10:01Z") == []
    assert lf.pending_required_of(ci, "b" * 40, REQUIRED, now=T) == []


@pytest.mark.parametrize(
    "run",
    [OLD_RUN, "1", "", "bad", "9" * 5000],
    ids=[
        "same",
        "older",
        "absent",
        "malformed",
        "oversize",
    ],
)
def test_later_summary_needs_a_known_newer_run(run: str) -> None:
    ci = _rerun_ci(["CI Summary"], going=[("CI Summary", LATER)], run=run)
    assert _held(ci, now="2026-10-05T15:30:00Z") == []


def test_later_summary_must_match_the_exact_job_and_have_no_other_required_red() -> (
    None
):
    now = "2026-10-05T15:30:00Z"
    assert (
        _held(_rerun_ci(["CI Summary"], [("CI Summary extra", LATER)]), now=now) == []
    )
    ci = _rerun_ci(["CI Summary", "lint"], [("CI Summary", LATER)])
    assert _held(ci, now=now) == []
    assert _held(ci, ["CI Summary"], now=now) == ["CI Summary"]


def test_a_policy_read_error_cannot_appear_as_an_empty_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unavailable(path: str) -> bytes:
        raise OSError("pending policy unavailable")

    loader = load_pending_required_policy.__globals__["__loader__"]
    monkeypatch.setattr(loader, "get_data", unavailable)
    with pytest.raises(OSError, match="pending policy unavailable"):
        _held(_rerun_ci(["CI Summary"], going=[("CI Summary", LATER)]))


def test_ordinary_pending_bound_must_be_positive_and_independent() -> None:
    template = (
        "pending_required:\n"
        "  bound_minutes: 80\n"
        "  pending_bound_minutes: MINUTES\n"
        '  summed_checks: {"CI Summary": "^Tests"}\n'
    )
    with pytest.raises(ValueError, match="pending_bound_minutes"):
        load_pending_required_policy(template.replace("MINUTES", "0"))
    policy = load_pending_required_policy(template.replace("MINUTES", "12.5"))
    assert (policy.pending_bound_minutes, policy.bound_minutes) == (12.5, 80)
