# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Unit tests for the ``CI Summary`` fail-closed poller gate (OMN-14127 fan-out).

These pin the DEFAULT-DENY / FAIL-CLOSED verdict policy that lets ``omnimarket``
drop the ``needs``-gated ``ci-summary`` (which went absent under fleet
saturation and wedged PRs forever) for a poller that always renders
a terminal state.

The load-bearing G2 proof is
``test_never_terminalizing_gate_is_pending_never_absent_or_pass``: a seeded gate
job that never terminalizes yields PENDING (poll again) → converted to FAILURE
at the caller's deadline — never SUCCESS and never absence.
"""

from __future__ import annotations

import ast
import copy
import json
import subprocess
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from scripts.ci import ci_summary_gate as gate
from scripts.ci.ci_summary_gate import (
    ACTOR_CONDITIONAL_CONTEXTS,
    DOCS_ONLY_MARKER_JOB,
    DOCS_ONLY_SKIPPABLE_GATE_JOBS,
    EXIT_FAILURE,
    EXIT_PENDING,
    EXIT_SUCCESS,
    EXPECTED_EXTERNAL_CONTEXTS,
    EXTERNAL_GOOD_CONCLUSIONS,
    SELF_JOB_NAME,
    SKIPPABLE_GATE_JOBS,
    SOFT_ALLOWLIST,
    STRICT_GATE_JOBS,
    CheckRunState,
    dedup_latest_check_runs,
    drop_superseded_skips,
    evaluate,
    evaluate_external,
    evaluate_external_sweep,
    replacement_run_in_flight,
)
from tests.unit.scripts.ci.registry_support import (
    read_shipped,
    shipped_request,
    write_resolved,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
CI_WORKFLOW = WORKFLOWS_DIR / "ci.yml"

pytestmark = pytest.mark.unit


def _job(
    name: str,
    *,
    status: str = "completed",
    conclusion: str | None = "success",
    run_attempt: int = 1,
) -> dict[str, object]:
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "run_attempt": run_attempt,
    }


def _healthy_jobs() -> list[dict[str, object]]:
    """A fully-passing snapshot: every gate completed+success, matrix complete."""

    jobs: list[dict[str, object]] = []
    for name in STRICT_GATE_JOBS:
        jobs.append(_job(name, conclusion="success"))
    for name in SKIPPABLE_GATE_JOBS:
        jobs.append(_job(name, conclusion="success"))
    # Dynamic test matrix: detect-changes succeeded (it is a skippable gate,
    # added above), so >= 1 split must exist and be completed.
    jobs.append(_job("Tests (Split 1/1)", conclusion="success"))
    # The poller's own job, still running while it evaluates.
    jobs.append(_job(SELF_JOB_NAME, status="in_progress", conclusion=None))
    return jobs


class TestRunningRowsHoldTheVerdictOmn20066:
    """In-run rows without a verdict must hold CI Summary at PENDING."""

    @pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending"])
    def test_running_unregistered_job_cannot_conclude_success(
        self, status: str
    ) -> None:
        jobs = _healthy_jobs()
        jobs.append(_job("Some New Job", status=status, conclusion=None))
        code, report = evaluate(jobs, run_attempt=1)
        assert code == EXIT_PENDING, report
        assert (
            "  default-deny sweep rows still running (PENDING, re-polled): Some New Job"
            in report
        )

    def test_running_job_then_completed_success_concludes_success(self) -> None:
        jobs = _healthy_jobs()
        jobs.append(_job("Some New Job", status="in_progress", conclusion=None))
        code, report = evaluate(jobs, run_attempt=1)
        assert code == EXIT_PENDING, report
        jobs[-1] = _job("Some New Job", conclusion="success")
        code, report = evaluate(jobs, run_attempt=1)
        assert code == EXIT_SUCCESS, report
        assert "default-deny sweep rows still running" not in report

    def test_running_job_then_completed_failure_fails(self) -> None:
        jobs = _healthy_jobs()
        jobs.append(_job("Some New Job", status="in_progress", conclusion=None))
        code, report = evaluate(jobs, run_attempt=1)
        assert code == EXIT_PENDING, report
        jobs[-1] = _job("Some New Job", conclusion="failure")
        code, report = evaluate(jobs, run_attempt=1)
        assert code == EXIT_FAILURE, report
        assert "default-deny sweep failures: Some New Job" in report
        assert "default-deny sweep rows still running" not in report

    def test_failure_wins_over_a_running_row(self) -> None:
        jobs = [
            *_healthy_jobs(),
            _job("Failed New Job", conclusion="failure"),
            _job("Some New Job", status="in_progress", conclusion=None),
        ]
        code, report = evaluate(jobs, run_attempt=1)
        assert code == EXIT_FAILURE, report
        assert "default-deny sweep failures: Failed New Job" in report

    @pytest.mark.parametrize(
        "name",
        [
            "Some Advisory Shadow Job",
            "Some Advisory Shadow Job / detect",
            SELF_JOB_NAME,
        ],
    )
    def test_allowlisted_running_rows_do_not_hold(self, name: str) -> None:
        jobs = _healthy_jobs()
        jobs.append(_job(name, status="in_progress", conclusion=None))
        code, report = evaluate(
            jobs, run_attempt=1, allowlist=frozenset({"Some Advisory Shadow Job"})
        )
        assert code == EXIT_SUCCESS, report
        assert "default-deny sweep rows still running" not in report

    def test_every_job_needing_ci_summary_is_allowlisted(self) -> None:
        """A job waiting on CI Summary must not deadlock the poller."""
        workflow = yaml.safe_load(CI_WORKFLOW.read_text())
        for job_id, job in workflow["jobs"].items():
            needs = job.get("needs", [])
            if isinstance(needs, str):
                needs = [needs]
            if "ci-summary" in needs:
                display_name = job.get("name") or job_id
                assert display_name in SOFT_ALLOWLIST, display_name

    def test_running_rows_are_reported_in_sorted_order(self) -> None:
        jobs = [
            *_healthy_jobs(),
            _job("Z New Job", status="waiting", conclusion=None),
            _job("A New Job", status="queued", conclusion=None),
        ]
        code, report = evaluate(jobs)
        assert code == EXIT_PENDING, report
        assert (
            "  default-deny sweep rows still running (PENDING, re-polled): "
            "A New Job, Z New Job" in report
        )

    @pytest.mark.parametrize("status", ["completed", "in_progress"])
    def test_provisional_cancellation_is_not_double_reported(self, status: str) -> None:
        row = _job("Some New Job", status=status, conclusion="cancelled")
        row["completed_at"] = "2026-10-02T12:00:00Z"
        code, report = evaluate(
            [*_healthy_jobs(), row],
            now=datetime(2026, 10, 2, 12, 0, 30, tzinfo=UTC),
            superseded_by_newer_run=True,
        )
        assert code == EXIT_PENDING, report
        assert "own-job cancellations awaiting the newer run: Some New Job" in report
        assert "default-deny sweep rows still running" not in report
        assert "default-deny sweep failures" not in report


# --------------------------------------------------------------------------- #
# Baseline: a fully-healthy snapshot passes.
# --------------------------------------------------------------------------- #


def test_healthy_snapshot_is_success() -> None:
    code, report = evaluate(_healthy_jobs())
    assert code == EXIT_SUCCESS, report


# --------------------------------------------------------------------------- #
# G2 PROOF: never-terminalizing / absent gate => never absent, never a pass.
# --------------------------------------------------------------------------- #


def test_never_terminalizing_gate_is_pending_never_absent_or_pass() -> None:
    """A gate stuck ``in_progress`` forever must be PENDING, never SUCCESS.

    This is the exact fleet-saturation shape: a required gate job that never
    reaches a terminal state. The old needs-based CI Summary went ABSENT here
    (no check-run at all) and wedged the PR. The poller instead keeps returning
    PENDING (exit 2), which the caller converts to FAILURE at the deadline —
    fail-closed, and the required context always posts a terminal state.
    """

    jobs = _healthy_jobs()
    # Seed: force one strict gate to hang forever.
    hung = STRICT_GATE_JOBS[0]
    jobs = [
        _job(hung, status="in_progress", conclusion=None) if j["name"] == hung else j
        for j in jobs
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_PENDING, report
    assert code != EXIT_SUCCESS


def test_absent_gate_is_pending_never_success() -> None:
    """A gate that has not appeared yet must be PENDING, never SUCCESS."""

    absent = STRICT_GATE_JOBS[3]
    jobs = [j for j in _healthy_jobs() if j["name"] != absent]
    code, report = evaluate(jobs)
    assert code == EXIT_PENDING, report


def test_empty_snapshot_is_pending_not_success() -> None:
    """An empty job list (nothing instantiated yet) must never be SUCCESS."""

    code, _ = evaluate([])
    assert code == EXIT_PENDING


# --------------------------------------------------------------------------- #
# Strict vs skippable semantics.
# --------------------------------------------------------------------------- #


def test_strict_gate_skipped_fails_closed() -> None:
    """A skipped STRICT gate = un-enforced = FAILURE (fail-on-skipped)."""

    target = STRICT_GATE_JOBS[5]
    jobs = [
        _job(target, conclusion="skipped") if j["name"] == target else j
        for j in _healthy_jobs()
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_strict_gate_failure_fails() -> None:
    target = STRICT_GATE_JOBS[2]
    jobs = [
        _job(target, conclusion="failure") if j["name"] == target else j
        for j in _healthy_jobs()
    ]
    code, _ = evaluate(jobs)
    assert code == EXIT_FAILURE


def test_occ_companion_merged_gate_is_not_expected() -> None:
    """OMN-20073: healthy CI passes without an OCC companion gate row."""
    name = "OCC Companion Merged Gate (OMN-15214)"
    assert name not in STRICT_GATE_JOBS
    assert name not in SKIPPABLE_GATE_JOBS
    jobs = _healthy_jobs()
    assert all(job["name"] != name for job in jobs)
    code, report = evaluate(jobs)
    assert code == EXIT_SUCCESS, report


def test_merge_hold_gate_is_strict_and_fails_closed() -> None:
    """OMN-15483: the hold gate must BLOCK, and must not be skippable.

    This registration is the entire mechanism for the controller half of the
    ticket. The merge NODE honoring the hold marker binds one consumer; the
    foreground Codex controller that performed every merge in OMN-15483's
    incident table contains no omnimarket code and cannot be bound by any
    amount of it. Enforcement therefore lives at the surface every consumer
    already respects — required status checks — and THIS strict slot is what
    makes it required. If the gate were merely present in ci.yml but not
    registered here, a held PR would still go required-green and every
    consumer would still land it: detection without enforcement.
    """

    gate = "Merge Hold Gate (OMN-15483)"
    assert gate in STRICT_GATE_JOBS
    assert gate not in SKIPPABLE_GATE_JOBS

    # Held PR (gate red) → FAILURE, and the gate is named in the report.
    jobs = [
        _job(gate, conclusion="failure") if j["name"] == gate else j
        for j in _healthy_jobs()
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report
    assert gate in report

    # Skipped → FAILURE. The job is unconditional in ci.yml (no needs/if), so a
    # skip is anomalous — and "skip the hold gate" is the obvious bypass.
    jobs = [
        _job(gate, conclusion="skipped") if j["name"] == gate else j
        for j in _healthy_jobs()
    ]
    code, _ = evaluate(jobs)
    assert code == EXIT_FAILURE

    # Absent entirely → PENDING (completeness anchor), never SUCCESS.
    jobs = [j for j in _healthy_jobs() if j["name"] != gate]
    code, _ = evaluate(jobs)
    assert code == EXIT_PENDING


def test_skippable_gate_skipped_is_success() -> None:
    """A SKIPPABLE gate may legitimately skip (docs-only PR) and still pass."""

    target = SKIPPABLE_GATE_JOBS[2]  # not Detect Changes (which drives the matrix)
    assert target != "Detect Changes"
    jobs = [
        _job(target, conclusion="skipped") if j["name"] == target else j
        for j in _healthy_jobs()
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_SUCCESS, report


def test_skippable_gate_failure_fails() -> None:
    target = SKIPPABLE_GATE_JOBS[2]
    jobs = [
        _job(target, conclusion="failure") if j["name"] == target else j
        for j in _healthy_jobs()
    ]
    code, _ = evaluate(jobs)
    assert code == EXIT_FAILURE


# --------------------------------------------------------------------------- #
# Default-deny sweep.
# --------------------------------------------------------------------------- #


def test_unlisted_failed_job_fails_via_sweep() -> None:
    """A failing job outside every gate list must still fail the summary."""

    jobs = _healthy_jobs()
    jobs.append(_job("Some Brand New Gate", conclusion="failure"))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_allowlisted_shadow_failure_is_tolerated() -> None:
    """An allowlisted advisory/shadow job may fail without failing the gate."""

    # Exercise the mechanism with an explicit allowlist so the test does not
    # depend on which advisory jobs production lists.
    allowlisted = "Some Advisory Shadow Job"
    jobs = _healthy_jobs()
    jobs.append(_job(allowlisted, conclusion="failure"))
    code, report = evaluate(jobs, allowlist=frozenset({allowlisted}))
    assert code == EXIT_SUCCESS, report
    # Negative control: the same failure with the production allowlist fails.
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_self_failure_does_not_self_fail() -> None:
    """A failed ``CI Summary`` row (prior attempt residue) must not self-fail."""

    jobs = _healthy_jobs()
    jobs.append(_job(SELF_JOB_NAME, status="completed", conclusion="failure"))
    # dedup keeps the most-blocking same-attempt row (the completed failure),
    # but the poller's own job is excluded from every check, so it is ignored.
    code, report = evaluate(jobs)
    assert code == EXIT_SUCCESS, report


# --------------------------------------------------------------------------- #
# Test-matrix completeness.
# --------------------------------------------------------------------------- #


def test_failed_split_fails_via_sweep() -> None:
    jobs = _healthy_jobs()
    jobs.append(_job("Tests (Split 2/2)", conclusion="failure"))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_detect_changes_success_but_no_splits_is_pending() -> None:
    """Splits are created async after detect-changes; zero present => PENDING."""

    jobs = [
        j for j in _healthy_jobs() if not str(j["name"]).startswith("Tests (Split ")
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_PENDING, report


def test_split_in_progress_is_pending() -> None:
    jobs = _healthy_jobs()
    jobs.append(_job("Tests (Split 2/2)", status="in_progress", conclusion=None))
    code, report = evaluate(jobs)
    assert code == EXIT_PENDING, report


def test_docs_only_pr_waives_matrix() -> None:
    """detect-changes skipped (docs-only) => the matrix is waived, gate passes."""

    jobs: list[dict[str, object]] = []
    for name in STRICT_GATE_JOBS:
        jobs.append(_job(name, conclusion="success"))
    for name in SKIPPABLE_GATE_JOBS:
        # docs-only: the whole docs-gated lane (incl. Detect Changes) skips.
        jobs.append(_job(name, conclusion="skipped"))
    jobs.append(_job(SELF_JOB_NAME, status="in_progress", conclusion=None))
    # No "Tests (Split …)" jobs exist at all on a docs-only PR.
    code, report = evaluate(jobs)
    assert code == EXIT_SUCCESS, report


# --------------------------------------------------------------------------- #
# run_attempt scoping (rerun hygiene).
# --------------------------------------------------------------------------- #


def test_run_attempt_scopes_out_stale_failed_row() -> None:
    """A failed row from attempt 1 must not fail an attempt-2 evaluation."""

    jobs = _healthy_jobs()
    for j in jobs:
        j["run_attempt"] = 2
    # Stale attempt-1 failure of a strict gate.
    jobs.append(_job(STRICT_GATE_JOBS[0], conclusion="failure", run_attempt=1))
    code, report = evaluate(jobs, run_attempt=2)
    assert code == EXIT_SUCCESS, report


# --------------------------------------------------------------------------- #
# Strict-list derivation is pinned to the real workflow + coverage honesty.
# --------------------------------------------------------------------------- #


def _ci_jobs() -> dict[str, dict]:
    return yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]


def test_every_gate_name_maps_to_a_real_ci_job() -> None:
    """Each strict/skippable gate display name must resolve to a ci.yml job.

    This pins the anchor to the actual workflow: a job rename that would
    silently drop a gate out of the poller's coverage breaks this test instead.
    """

    jobs = _ci_jobs()
    display_names: set[str] = set(jobs.keys())
    for defn in jobs.values():
        if isinstance(defn, dict) and defn.get("name"):
            display_names.add(str(defn["name"]))
    # OMN-26822: a check of the Short Checks job reports a row of its own, by its step's name.
    display_names |= {
        str(step["name"]) for step in jobs["short-checks"]["steps"] if step.get("id")
    }

    for gate_name in (*STRICT_GATE_JOBS, *SKIPPABLE_GATE_JOBS):
        if " / " in gate_name:
            # Reusable-workflow caller: "<caller display> / <inner job name>",
            # where <caller display> is the caller job's `name:` when it sets
            # one and its job KEY otherwise. Both shapes occur in this file --
            # `zone-filter` sets no name and reads from its key; the OMN-18031
            # `route` job sets one and reads from it -- so the caller segment
            # is resolved against display names, which already include every
            # key (see `display_names` above).
            caller = gate_name.split(" / ", 1)[0]
            assert caller in display_names, (
                f"gate {gate_name!r}: caller job {caller!r} is not a ci.yml job"
            )
        else:
            assert gate_name in display_names, (
                f"gate {gate_name!r} does not match any ci.yml job name or key"
            )


def test_strict_and_skippable_are_disjoint() -> None:
    assert not (set(STRICT_GATE_JOBS) & set(SKIPPABLE_GATE_JOBS))


def _ci_summary_gate_invocations() -> list[str]:
    """Every ``ci_summary_gate.py`` command line inside ci.yml's ci-summary job."""

    job = _ci_jobs()["ci-summary"]
    lines: list[str] = []
    for step in job.get("steps", []):
        for line in str(step.get("run", "")).splitlines():
            stripped = line.strip()
            # Only real invocations — not the prose comments that name the file.
            if stripped.startswith("python3 ") and "ci_summary_gate.py" in stripped:
                lines.append(stripped)
    return lines


def test_ci_yml_wires_l4_check_runs_file_and_actor() -> None:
    """L4 is OPT-IN at the CLI: ``--check-runs-file`` defaults to ``None``, and
    ``main()`` skips the entire external-context layer when it is absent
    (exit code then reflects layers 1-3 only). That makes ci.yml's invocation
    the single load-bearing wire for all
    ``EXPECTED_EXTERNAL_CONTEXTS`` assertions — dropping the flag in a refactor
    would silently revert this gate to its pre-L4 behavior with every unit test
    still green. This pins the wire so that regression fails here instead.
    """

    invocations = _ci_summary_gate_invocations()
    assert invocations, "ci-summary job invokes ci_summary_gate.py nowhere"

    for cmd in invocations:
        assert "--check-runs-file" in cmd, (
            "ci-summary invocation omits --check-runs-file; L4 "
            f"({len(EXPECTED_EXTERNAL_CONTEXTS)} external contexts) would "
            f"silently no-op: {cmd!r}"
        )
        assert "--actor" in cmd, (
            "ci-summary invocation omits --actor; ACTOR_CONDITIONAL_CONTEXTS "
            f"cannot be resolved and would gap for every actor: {cmd!r}"
        )


def test_ci_summary_job_can_read_check_runs() -> None:
    """The L4 fetch needs ``checks: read``. Without it the ``gh api`` call 403s,
    ci.yml's ``|| echo "[]"`` fallback writes an empty array, and every external
    context reads as unobserved — a permanent PENDING->FAILURE wedge rather
    than a working gate. Pin the permission that keeps L4 evaluable.
    """

    permissions = _ci_jobs()["ci-summary"].get("permissions") or {}
    assert permissions.get("checks") == "read", (
        f"ci-summary job needs `checks: read` for the L4 "
        f"commits/{{sha}}/check-runs fetch; got {permissions!r}"
    )


def test_ci_summary_l4_uses_pr_head_sha_not_merge_sha() -> None:
    """``commits/{sha}/check-runs`` is keyed by commit. On ``pull_request`` the
    run's own ``github.sha`` is the ephemeral merge commit, which carries none
    of the other workflows' check-runs — resolving L4 against it would make
    all external contexts permanently missing. Pin that HEAD_SHA prefers the
    PR head.
    """

    job = _ci_jobs()["ci-summary"]
    head_sha_exprs = [
        str((step.get("env") or {}).get("HEAD_SHA", ""))
        for step in job.get("steps", [])
        if (step.get("env") or {}).get("HEAD_SHA")
    ]
    assert head_sha_exprs, "ci-summary defines no HEAD_SHA for the L4 fetch"
    for expr in head_sha_exprs:
        assert "pull_request.head.sha" in expr, (
            "HEAD_SHA must resolve to the PR head SHA on pull_request events, "
            f"not the merge commit: {expr!r}"
        )


def test_external_contexts_are_disclosed_and_disjoint_from_in_run_gates() -> None:
    """L4 EXPECTED_EXTERNAL_CONTEXTS must be non-empty and not overlap L1/L2.

    A context produced INSIDE ci.yml's own run belongs in STRICT/SKIPPABLE
    (L1/L2), not in the L4 external-context tuple — the two layers read
    different APIs (in-run jobs vs. commits/{sha}/check-runs) and must not
    double-count the same producer.
    """

    assert EXPECTED_EXTERNAL_CONTEXTS, "L4 external-context set must be non-empty"
    in_run = set(STRICT_GATE_JOBS) | set(SKIPPABLE_GATE_JOBS)
    overlap = in_run & set(EXPECTED_EXTERNAL_CONTEXTS)
    assert not overlap, f"L4 must be disjoint from in-run gates: {overlap}"


def test_report_discloses_external_context_layer() -> None:
    _, report = evaluate(_healthy_jobs())
    assert "L4 EXPECTED_EXTERNAL_CONTEXTS" in report
    assert str(len(EXPECTED_EXTERNAL_CONTEXTS)) in report


# --------------------------------------------------------------------------- #
# L4: external-context layer (other workflow files via commits/{sha}/check-runs).
# --------------------------------------------------------------------------- #


def _check_run(
    name: str,
    *,
    status: str = "completed",
    conclusion: str | None = "success",
    started_at: str = "2026-08-13T00:00:00Z",
) -> dict[str, object]:
    return {
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "started_at": started_at,
    }


def _healthy_check_runs() -> list[dict[str, object]]:
    return [_check_run(name) for name in EXPECTED_EXTERNAL_CONTEXTS]


def test_external_all_present_success_is_success() -> None:
    code, report = evaluate_external(_healthy_check_runs())
    assert code == EXIT_SUCCESS, report


def test_external_unfetchable_check_runs_is_pending_never_success() -> None:
    """``check_runs is None`` (fetch failed) must be PENDING, never a blind pass."""

    code, report = evaluate_external(None)
    assert code == EXIT_PENDING, report
    assert code != EXIT_SUCCESS


def test_external_context_missing_is_pending_never_success() -> None:
    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = [r for r in _healthy_check_runs() if r["name"] != target]
    code, report = evaluate_external(runs)
    assert code == EXIT_PENDING, report
    assert target in report


def test_external_context_skipped_fails_closed() -> None:
    """L4 has no re-derived skip precondition: 'skipped' fails closed here,
    unlike the in-run L2 SKIPPABLE_GATE_JOBS treatment."""

    target = EXPECTED_EXTERNAL_CONTEXTS[1]
    runs = [
        _check_run(target, conclusion="skipped") if r["name"] == target else r
        for r in _healthy_check_runs()
    ]
    code, report = evaluate_external(runs)
    assert code == EXIT_FAILURE, report


def test_external_context_failure_fails_closed() -> None:
    target = EXPECTED_EXTERNAL_CONTEXTS[2]
    runs = [
        _check_run(target, conclusion="failure") if r["name"] == target else r
        for r in _healthy_check_runs()
    ]
    code, report = evaluate_external(runs)
    assert code == EXIT_FAILURE, report


def test_external_context_in_progress_is_pending() -> None:
    target = EXPECTED_EXTERNAL_CONTEXTS[3]
    runs = [
        _check_run(target, status="in_progress", conclusion=None)
        if r["name"] == target
        else r
        for r in _healthy_check_runs()
    ]
    code, report = evaluate_external(runs)
    assert code == EXIT_PENDING, report


def test_external_good_conclusions_is_success_only() -> None:
    """L4's good-conclusion set must be strictly {'success'} — no leniency."""

    assert frozenset({"success"}) == EXTERNAL_GOOD_CONCLUSIONS


def test_live_actor_conditional_registry_is_empty() -> None:
    """The shipped registry claims no exemption for anyone.

    Its only entry was `gate / CodeRabbit Thread Check`, removed with
    CodeRabbit itself in OMN-16933.
    """

    assert ACTOR_CONDITIONAL_CONTEXTS == {}


def test_actor_conditional_context_legitimately_absent_for_named_actor() -> None:
    """A context whose producer skips for one actor must NOT count as a gap
    for that actor, but must still gap for everyone else.

    Driven off an INJECTED synthetic registry rather than the shipped one,
    which is empty as of OMN-16933. Asserting only "the registry is empty"
    would let the mechanism rot until the next actor-scoped producer wedged a
    lane, so the behaviour is still exercised end to end.
    """

    context = EXPECTED_EXTERNAL_CONTEXTS[0]
    synthetic = {context: frozenset({"dependabot[bot]"})}
    runs = [r for r in _healthy_check_runs() if r["name"] != context]

    code, report = evaluate_external(
        runs, actor="dependabot[bot]", actor_conditional=synthetic
    )
    assert code == EXIT_SUCCESS, report

    code2, report2 = evaluate_external(
        runs, actor="some-human", actor_conditional=synthetic
    )
    assert code2 == EXIT_PENDING, report2
    assert context in report2


def test_empty_registry_gaps_for_every_actor() -> None:
    """Falsification control for the test above: with the SHIPPED (empty)
    registry, the identical payload and the identical actor must block."""

    context = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = [r for r in _healthy_check_runs() if r["name"] != context]

    for actor in ("dependabot[bot]", "some-human"):
        code, report = evaluate_external(runs, actor=actor)
        assert code == EXIT_PENDING, report
        assert context in report


def test_falsification_control_each_external_entry_is_load_bearing() -> None:
    """Deleting any one EXPECTED_EXTERNAL_CONTEXTS entry from the asserted set
    must flip a fixture with that context RED from FAILURE to SUCCESS —
    proving every entry actually participates in the verdict, not just sits
    in the tuple unused."""

    for missing_context in EXPECTED_EXTERNAL_CONTEXTS:
        runs = [
            _check_run(missing_context, conclusion="failure")
            if r["name"] == missing_context
            else r
            for r in _healthy_check_runs()
        ]
        pruned = tuple(n for n in EXPECTED_EXTERNAL_CONTEXTS if n != missing_context)

        code_with, _ = evaluate_external(runs, expected=EXPECTED_EXTERNAL_CONTEXTS)
        assert code_with == EXIT_FAILURE, missing_context

        code_without, _ = evaluate_external(runs, expected=pruned)
        assert code_without == EXIT_SUCCESS, (
            f"{missing_context!r} is not load-bearing: removing it from the "
            "asserted set did not flip a red fixture to green"
        )


def test_dedup_latest_check_runs_keeps_most_recent_row() -> None:
    runs = [
        _check_run("X", conclusion="success", started_at="2026-08-13T00:00:00Z"),
        _check_run("X", conclusion="failure", started_at="2026-08-13T00:05:00Z"),
    ]
    latest = dedup_latest_check_runs(runs)
    assert latest["X"].conclusion == "failure"


def test_dedup_latest_check_runs_tie_breaks_toward_more_blocking() -> None:
    runs = [
        _check_run("Y", conclusion="success", started_at="2026-08-13T00:00:00Z"),
        _check_run("Y", conclusion="failure", started_at="2026-08-13T00:00:00Z"),
    ]
    latest = dedup_latest_check_runs(runs)
    assert latest["Y"].conclusion == "failure"


# --------------------------------------------------------------------------- #
# RED-REPLAY: PR #1968-shaped fixture — deploy-gate red, everything else green.
# --------------------------------------------------------------------------- #


def test_red_replay_deploy_gate_red_now_fails() -> None:
    """omnimarket#1968 (2026-07-30): merged with 'CI Summary' = success while
    'deploy-gate / deploy-gate' = failure on the same head SHA, because
    deploy-gate was not required on dev, directly or transitively — the
    in-run poller never saw it (separate workflow file, separate run) and
    branch protection didn't require it there either. This fixture pins that
    the same shape now evaluates FAILURE via the L4 layer alone."""

    assert "deploy-gate / deploy-gate" in EXPECTED_EXTERNAL_CONTEXTS
    runs = [
        _check_run("deploy-gate / deploy-gate", conclusion="failure")
        if r["name"] == "deploy-gate / deploy-gate"
        else r
        for r in _healthy_check_runs()
    ]
    code, report = evaluate_external(runs)
    assert code == EXIT_FAILURE, report
    assert "deploy-gate / deploy-gate" in report


# --------------------------------------------------------------------------- #
# COMPLETENESS TEST — the real deliverable (doctrine: "no enumeration of what
# is not enforced; the only way a job escapes assertion is an explicit
# code-level exemption entry with a one-line reason").
#
# Parses EVERY .github/workflows/*.yml, derives every job reachable from an
# `on.pull_request` trigger that can target `dev` (a `branches:` list
# containing "dev", or no `branches:` filter at all — which fires for every
# base branch), and asserts that set == STRICT | SKIPPABLE | EXTERNAL |
# EXEMPT. A newly added, unclassified workflow job fails this test until it
# is triaged into one of the four buckets — that is what mechanically keeps
# "enforce everything" flipped after this PR merges.
# --------------------------------------------------------------------------- #

# EXEMPT: (workflow filename, job key) -> one-line reason. Every entry here is
# a job that CAN be triggered by a pull_request targeting dev/main but is
# deliberately NOT asserted (not STRICT, not SKIPPABLE, not in
# EXPECTED_EXTERNAL_CONTEXTS). `continue-on-error: true` / `|| true` on an
# enforcing step is NOT a valid reason to land here — every reason below is
# either a self-declared non-validator (automation/observer/post-merge), a
# self-declared staged/deferred promotion, or an explicitly time-boxed
# deferral with a stated follow-up condition.
EXEMPT_CONTEXTS: dict[tuple[str, str], str] = {
    ("hook-push-rehearsal.yml", "hook-push-rehearsal"): (
        "OMN-17427 hook push rehearsal, a call to an omnibase_core reusable "
        "workflow and not a required context of dev. This scan did not read it "
        "until OMN-26815 gave its pull_request trigger a types list."
    ),
    ("delegation-health-check.yml", "delegation-health-check"): (
        "OMN-25514: a dev signal that reads lab and stability verdicts, in no "
        "required list; it runs on schedule and push to dev, and a dated "
        "sweep exclusion admits the red row a head that ran the old "
        "pull_request caller still carries."
    ),
    # --- duplicate-name internal "wait for repo-evidence / dod-verify"
    # precondition jobs. Each produces a check-run literally named "Repo
    # Evidence Dependency" (same display name as ci.yml's own STRICT gate),
    # but it is a *local* precondition for that one workflow's own next job,
    # not an independently required context — the actual required gate is
    # "repo-evidence / dod-verify" (L4, asserted).
    ("auto-merge.yml", "occ-preflight"): (
        "internal precondition-wait job (blocks this workflow's own "
        "auto-merge job until repo-evidence / dod-verify posts); not "
        "independently required — repo-evidence / dod-verify is the real "
        "gate and IS asserted (L4)."
    ),
    ("dep-health-gate.yml", "occ-preflight"): (
        "internal precondition-wait job (blocks this workflow's own "
        "dep-health job); not independently required — repo-evidence / "
        "dod-verify is the real gate and IS asserted (L4)."
    ),
    ("market-skill-baseline.yml", "occ-preflight"): (
        "internal precondition-wait job; not independently required — "
        "repo-evidence / dod-verify is the real gate and IS asserted (L4)."
    ),
    ("plugin-compat-gate.yml", "occ-preflight"): (
        "internal precondition-wait job; not independently required — "
        "repo-evidence / dod-verify is the real gate and IS asserted (L4)."
    ),
    ("validator-runtime-profiles.yml", "repo-evidence-preflight"): (
        "internal precondition-wait job; not independently required — "
        "repo-evidence / dod-verify is the real gate and IS asserted (L4)."
    ),
    # --- OMN-18127: the cross-repo CI bus overlay parity gate.
    ("ci-bus-overlay-parity.yml", "ci-bus-overlay-parity"): (
        "cross-repo parity gate (OMN-18127) shipped ADVISORY on purpose, so "
        "exempt rather than external FOR NOW. It compares this repo's "
        "config/ci_bus_lanes.yaml against the omnibase_infra publisher model "
        "resolved live from that repo's dev. Promotion into "
        "EXPECTED_EXTERNAL_CONTEXTS is a deliberate follow-up on the same "
        "ticket, on the terms omnibase_infra#3371 recorded for its sibling "
        "gate: asserting a context that already-open PRs have produced no run "
        "for wedges the CI Summary umbrella for every one of them, since "
        "their head shas predate this workflow. The job HAS a measured pass "
        "(run 34444520764, green at 2026-09-10T06:36:04Z against "
        "omnibase_infra@dev bcbbf906), so the promotion is a scheduling "
        "decision rather than a missing-evidence one."
    ),
    # --- automation / observer workflows: self-declared non-blocking, or
    # structurally incapable of gating (post-merge triggers).
    ("auto-merge.yml", "auto-merge"): (
        "auto-merge enabler automation (arms GH auto-merge on pull_request "
        "opened), not a PR content validator — does not itself gate the "
        "merge decision."
    ),
    ("auto-tag-on-merge.yml", "auto-tag"): (
        "post-merge automation (if: pull_request.merged == true) — "
        "structurally cannot gate the merge that already happened."
    ),
    ("auto-tag-on-merge.yml", "reopen-dev"): (
        "post-merge automation (needs auto-tag, which runs only on a merged "
        "release PR) — structurally cannot gate the merge that already happened."
    ),
    # --- OMN-19554: the report-only contract walker.
    ("contract-walker.yml", "contract-walker"): (
        "self-declared report-only, non-validating job by operator ruling "
        "2026-09-25 (golden-chain validation plan r4 Phase 3); the walker "
        "exits 0 on every finding, so it cannot gate a merge. The enforcing "
        "gate on typed state machines is analyze_fsm in "
        "tests/unit/contracts/test_walkable_state_machines.py (OMN-19547), a "
        "ci.yml step already asserted by CI Summary. Its pull_request paths "
        "filter would also make it legitimately absent on most PRs, so "
        "asserting it would wedge CI Summary. If the walker is ever promoted "
        "to fail on findings, this entry moves to EXPECTED_EXTERNAL_CONTEXTS "
        "in the same PR."
    ),
    # The customer installer's real platform runs (OMN-25070). They run on a
    # push to dev that changes the installer, and on demand, never on a pull
    # request, so asserting them would wedge CI Summary; a red run turns dev
    # red. The installer's platform, checksum and conflict cases run in the
    # Tests job on every pull request.
    ("onex-installer.yml", "linux-x86_64"): (
        "installer run on Linux x86_64 after a push to dev; never on a pull "
        "request, so asserting it would wedge CI Summary."
    ),
    ("onex-installer.yml", "linux-arm64"): (
        "installer run on Linux arm64 after a push to dev; never on a pull "
        "request, so asserting it would wedge CI Summary."
    ),
    ("onex-installer.yml", "macos-arm64"): (
        "installer run on Apple Silicon macOS after a push to dev; never on a pull "
        "request, so asserting it would wedge CI Summary."
    ),
    ("onex-installer.yml", "macos-intel"): (
        "installer run on Intel macOS after a push to dev; never on a pull "
        "request, so asserting it would wedge CI Summary."
    ),
    ("todo-audit-on-merge.yml", "todo-audit"): (
        "post-merge automation (if: pull_request.merged == true) — "
        "structurally cannot gate the merge that already happened."
    ),
    # --- self-declared staged / deliberately-deferred promotion.
    ("dep-health-gate.yml", "dep-health"): (
        "Phase 1 advisory by explicit design (file header: 'Phase 1 "
        "(advisory): no baseline file -> run sweep, upload artifact, exit "
        "0'); Phase 2 blocking activates automatically once "
        ".onex_state/dep_health_baseline.json is committed — no separate "
        "promotion PR needed then; out of this wave's scope."
    ),
    ("shellcheck-gate.yml", "shell-hygiene"): (
        "self-declared 'can be promoted to a required status check' — "
        "promotion deliberately deferred."
    ),
    ("product-readiness-shadow.yml", "lint-shadow"): (
        "Phase-3 canary, self-declared 'ENFORCING BUT NON-REQUIRED' — "
        "cutover explicitly gated on a zero-disagreement window + "
        "maintainer approval."
    ),
    ("product-readiness-shadow.yml", "typecheck-shadow"): (
        "Phase-3 canary, self-declared 'ENFORCING BUT NON-REQUIRED' — "
        "cutover explicitly gated on a zero-disagreement window + "
        "maintainer approval."
    ),
    ("product-readiness-shadow.yml", "tests-shadow"): (
        "Phase-3 canary, self-declared 'ENFORCING BUT NON-REQUIRED' — "
        "cutover explicitly gated on a zero-disagreement window + "
        "maintainer approval."
    ),
    ("product-readiness-shadow.yml", "product-readiness"): (
        "Phase-3 canary, self-declared 'ENFORCING BUT NON-REQUIRED' — "
        "cutover explicitly gated on a zero-disagreement window + "
        "maintainer approval."
    ),
    ("product-readiness-shadow.yml", "reason-graph"): (
        "Phase-3 canary, self-declared 'ENFORCING BUT NON-REQUIRED'; "
        "removed from omnimarket dev branch protection 2026-07-25 — "
        "cutover explicitly gated on a zero-disagreement window + "
        "maintainer approval."
    ),
    ("kb-doc-gate.yml", "kb-doc-gate"): (
        "OMN-16589 P1 pilot: thin uses: caller of the omniclaude-hosted "
        "kb-doc-gate-reusable.yml (transition mode). NOT wired as a "
        "required status check yet — the required-check flip is explicit "
        "follow-up scope, tracked on OMN-16589, once the pilot "
        "(omnibase_core + omnimarket) proves green on real PRs."
    ),
    # --- path-filtered validators, explicitly out of this wave's scope (not
    # named in the enforce-everything build-order plan for omnimarket).
    # Promotion requires the two-step order-of-operations sequence (convert
    # paths: to always-fire + in-job short-circuit, merge, observe one green
    # PR cycle, THEN assert) — promoting an unproven reporter straight to L4
    # is the documented wedge trap.
    ("market-skill-baseline.yml", "market-skill-baseline"): (
        "path-filtered validator; promotion deferred pending the "
        "path-filter->always-fire conversion + one observed proving PR "
        "cycle; not in this wave's scope."
    ),
    ("plugin-compat-gate.yml", "plugin-compat-handshake"): (
        "path-filtered validator; promotion deferred pending the "
        "path-filter->always-fire conversion + one observed proving PR "
        "cycle; not in this wave's scope."
    ),
    # --- security-scan.yml: pull_request trigger newly added by this PR.
    # Unproven PR-event reporters — never posted a check-run on a
    # pull_request event before. Promoting an unproven reporter straight to
    # L4 is the documented wedge trap; deferred pending one observed green
    # run on a real PR.
    ("security-scan.yml", "dependency-scan"): (
        "pull_request trigger newly added by this PR; unproven PR-event "
        "reporter — promotion to L4 deferred pending one observed green "
        "run on a real PR (order-of-operations rule); follow-up required."
    ),
    ("security-scan.yml", "secret-scan"): (
        "pull_request trigger newly added by this PR; unproven PR-event "
        "reporter — promotion to L4 deferred pending one observed green "
        "run on a real PR (order-of-operations rule); follow-up required."
    ),
    ("security-scan.yml", "codeql"): (
        "pull_request trigger newly added by this PR; unproven PR-event "
        "reporter — promotion to L4 deferred pending one observed green "
        "run on a real PR (order-of-operations rule); follow-up required."
    ),
}

# ci.yml jobs covered by the L1/L2/L3 architecture without an individual
# named entry in STRICT_GATE_JOBS/SKIPPABLE_GATE_JOBS: the dynamic test
# matrix, the reusable merge-hold-gate caller
# (covered by the L3 default-deny sweep — no legitimate skip path, so any
# non-good conclusion still fails the gate even though it isn't individually
# named), and the poller's own self-referential job.
_CI_YML_STRUCTURALLY_COVERED_KEYS: frozenset[str] = frozenset(
    {
        "test",  # dynamic "Tests (Split N/M)" matrix — see the matrix rule.
        "merge-hold-gate",  # reusable caller; covered by the L3 default-deny sweep.
        "ci-summary",  # the poller's own job (SELF_JOB_NAME).
        # OMN-24562: the parallel lint group jobs. The strict `lint` aggregate needs all of them
        # and fails on any result but success (a skipped or cancelled group included), and the
        # L3 default-deny sweep fails on a failed group, so no group needs its own entry.
        "lint-group-1",
        "lint-group-2",
        "lint-group-3",
        "lint-group-4",
        "lint-group-5",
        "lint-group-6",
        # OMN-16662: `docs-only-marker` is a SIGNAL job, not a gate. It asserts
        # nothing and can never fail — its whole body is an echo. The poller
        # reads its *conclusion* to derive docs_only (see
        # DOCS_ONLY_MARKER_JOB), so it is structurally covered by that
        # mechanism, and the L3 default-deny sweep still catches it if it were
        # ever to conclude `failure`/`cancelled`. Adding it to a gate tuple
        # would be wrong: it legitimately reports `skipped` on every non-docs
        # PR, which is exactly the state the gates are built to reject.
        "docs-only-marker",
        # OMN-27617: the TUI Pilot matrix (`TUI Pilot (OMN-27617) (Split N/9)`). Its legs skip only
        # on a docs-only PR, and the L3 default-deny sweep fails CI Summary on a failed or
        # cancelled leg; naming the legs in a gate tuple changes the bytes the recorded-head replay pins.
        "tui-pilot",
        # OMN-27589: the lab rollout samples. A failed job is caught by the L3 default-deny sweep; naming it
        # in a gate tuple changes the bytes the recorded-head replay pins.
        "lab-rollout-samples",
        # OMN-26822: the job whose steps are the short checks. Each step is judged under its own
        # name; the default-deny sweep fails the job itself when its environment does not come up.
        "short-checks",
        # Overlay Main Load: unconditional, no skip path other than the fork
        # guard; covered by the L3 default-deny sweep, not individually named
        # (naming it in STRICT_GATE_JOBS changes the bytes the recorded-head
        # replay pins).
        "overlay-main-load",
        # Undeclared Read Check (OMN-26424): unconditional apart from the same fork guard; covered by the L3 default-deny sweep.
        "undeclared-read-check",
        # OMN-26446: the dev push tree-pass probe. It reports `skipped` on every
        # pull request and merge group run, and on a dev push a failed probe is a
        # non-good conclusion the L3 default-deny sweep fails; the verdict job
        # (`Dev Push Full Suite Reuse`) also reads its result through `needs`.
        "dev-tree-pass-probe",
    }
)


def _yaml_on_block(doc: dict) -> dict | list | None:
    # PyYAML's default (non-1.2) resolver parses the bare `on:` mapping key as
    # the boolean `True`, not the string "on".
    if True in doc:
        return doc[True]
    return doc.get("on")


def _pull_request_targets_dev(pr_cfg: object) -> bool:
    """True if this pull_request trigger can fire against `dev` (or is
    unrestricted, which fires against every base branch including dev)."""

    if pr_cfg is None:
        return False
    branches = pr_cfg.get("branches") if isinstance(pr_cfg, dict) else None
    if branches is None:
        return True
    return "dev" in branches


def _iter_pr_triggered_jobs() -> list[tuple[str, str, str]]:
    """Yield (workflow_filename, job_key, display_name) for every job
    reachable from a `pull_request` trigger targeting `dev` across every
    workflow file in this repo."""

    found: list[tuple[str, str, str]] = []
    for path in sorted(WORKFLOWS_DIR.glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        if not isinstance(doc, dict):
            continue
        on_block = _yaml_on_block(doc)
        if not isinstance(on_block, dict):
            continue
        pr_cfg = on_block.get("pull_request")
        if pr_cfg is None or not _pull_request_targets_dev(pr_cfg):
            continue
        jobs = doc.get("jobs", {})
        if not isinstance(jobs, dict):
            continue
        for job_key, job_def in jobs.items():
            display = job_key
            if isinstance(job_def, dict) and job_def.get("name"):
                display = str(job_def["name"])
            found.append((path.name, str(job_key), str(display)))
    return found


def _matches_target(
    job_key: str, display: str, targets: frozenset[str] | set[str]
) -> bool:
    """True if ``display`` is directly in ``targets``, OR the caller segment of
    a compound "<caller display> / <inner job name>" entry resolves to this job.

    A reusable-workflow caller job (``uses:``) surfaces in the GitHub check-
    runs / jobs API as ``"<caller display> / <inner job name>"``, where
    ``<caller display>`` is the caller job's ``name:`` when it sets one and its
    job KEY otherwise. Both shapes are live in this repo's ci.yml —
    ``zone-filter`` sets no ``name:`` and reads from its key, while OMN-18031's
    ``route`` job sets one and reads from it — verified against omnibase_infra
    run 35337599072, whose jobs API returns ``"Runner Route (OMN-18031) /
    route"`` and ``"zone-filter / Zone Filter (docs-only check)"`` side by side.
    So both candidates are tried. Static YAML parsing cannot resolve the inner
    job name for a CROSS-REPO reusable (it lives in another repo's workflow
    file), so this mirrors the same caller-prefix matching
    :func:`scripts.ci.ci_summary_gate._is_allowlisted` already uses at runtime
    for exactly this shape.
    """

    if display in targets:
        return True
    # The caller segment is the caller job's `name:` when it sets one and its
    # job KEY otherwise, so both are tried. `zone-filter` sets no name;
    # OMN-18031's `route` job does.
    prefixes = {f"{job_key} / ", f"{display} / "}
    return any(t.startswith(prefix) for t in targets for prefix in prefixes)


def test_every_pr_triggered_job_is_classified() -> None:
    """The completeness anchor: every job reachable from `pull_request` (to
    dev) across every workflow file must resolve to STRICT, SKIPPABLE,
    EXTERNAL, or EXEMPT. A new, unclassified workflow job fails this test."""

    external = set(EXPECTED_EXTERNAL_CONTEXTS)
    ci_yml_targets = (
        set(STRICT_GATE_JOBS) | set(SKIPPABLE_GATE_JOBS) | set(SOFT_ALLOWLIST)
    )
    unclassified: list[str] = []

    for filename, job_key, display in _iter_pr_triggered_jobs():
        if filename == "ci.yml":
            in_targets = _matches_target(job_key, display, ci_yml_targets)
            in_structural = job_key in _CI_YML_STRUCTURALLY_COVERED_KEYS
            if not (in_targets or in_structural):
                unclassified.append(
                    f"{filename}::{job_key} (name={display!r}) — not in "
                    "STRICT_GATE_JOBS, SKIPPABLE_GATE_JOBS, SOFT_ALLOWLIST, or "
                    "_CI_YML_STRUCTURALLY_COVERED_KEYS"
                )
            continue

        in_external = _matches_target(job_key, display, external)
        in_exempt = (filename, job_key) in EXEMPT_CONTEXTS
        if not (in_external or in_exempt):
            unclassified.append(
                f"{filename}::{job_key} (name={display!r}) — not in "
                "EXPECTED_EXTERNAL_CONTEXTS and not in EXEMPT_CONTEXTS"
            )

    assert not unclassified, (
        "unclassified PR-triggered job(s) found — every job reachable from "
        "pull_request must be STRICT, SKIPPABLE, EXTERNAL, or EXEMPT with a "
        "reason:\n  " + "\n  ".join(unclassified)
    )


def test_exempt_reasons_are_nonempty() -> None:
    for key, reason in EXEMPT_CONTEXTS.items():
        assert reason.strip(), f"{key} has an empty exemption reason"


def test_exempt_and_external_are_disjoint() -> None:
    """A (file, job_key) pair should not be BOTH exempt and asserted — that
    would mean the exemption reason is dead/contradicted."""

    external_names = set(EXPECTED_EXTERNAL_CONTEXTS)
    for filename, job_key in EXEMPT_CONTEXTS:
        for f, k, display in _iter_pr_triggered_jobs():
            if f == filename and k == job_key:
                assert display not in external_names, (
                    f"{filename}::{job_key} is both EXEMPT and asserted "
                    f"(display name {display!r} is in EXPECTED_EXTERNAL_CONTEXTS)"
                )


def test_no_asserted_external_workflow_has_a_pull_request_paths_filter() -> None:
    """A job that IS asserted (L4) must always produce a check-run — a
    `paths:` filter under its `pull_request` trigger would make it silently
    absent on PRs that don't touch the filtered paths, and an asserted-but-
    silently-absent context is a permanent PENDING->FAILURE wedge."""

    external = set(EXPECTED_EXTERNAL_CONTEXTS)
    offenders: list[str] = []
    for path in sorted(WORKFLOWS_DIR.glob("*.yml")):
        doc = yaml.safe_load(path.read_text())
        if not isinstance(doc, dict):
            continue
        on_block = _yaml_on_block(doc)
        if not isinstance(on_block, dict):
            continue
        pr_cfg = on_block.get("pull_request")
        if not isinstance(pr_cfg, dict) or "paths" not in pr_cfg:
            continue
        jobs = doc.get("jobs", {})
        if not isinstance(jobs, dict):
            continue
        for job_key, job_def in jobs.items():
            display = job_key
            if isinstance(job_def, dict) and job_def.get("name"):
                display = str(job_def["name"])
            if display in external:
                offenders.append(f"{path.name}::{job_key} (name={display!r})")

    assert not offenders, (
        "asserted (L4) job(s) with a pull_request `paths:` filter — convert "
        "to always-fire + in-job short-circuit before asserting:\n  "
        + "\n  ".join(offenders)
    )


# --------------------------------------------------------------------------- #
# OMN-16662: docs-only skip tier.
#
# The operator ruling for this family is that a Markdown/badge/README PR must
# not pay for the heavy code-verification suite, while the doc gates keep
# running. `Coverage Sweep Gate` is omnimarket's single largest docs-only cost
# (22 of the 55 ci.yml runner-minutes measured on the docs-only PR #2148,
# head 67d49549) and is a full `pytest --cov` over `src/` — it cannot change
# verdict when only Markdown moved.
#
# It is a STRICT_GATE_JOBS member, and that is deliberately load-bearing: the
# OMN-16217 draft gate depends on "a `skipped` conclusion -- draft-induced or
# otherwise -- still fails CI Summary closed". So the relaxation must be
# CONDITIONAL, never a move into SKIPPABLE_GATE_JOBS.
#
# `ci-summary` takes its verdict from the actions/runs/{id}/jobs payload, which
# carries no job OUTPUTS, so it does not consume
# `needs.zone-filter.outputs.docs_only` the way omnibase_core's `quality-gate`
# does (OMN-16625). Instead a tiny in-run marker job carries the bit: the
# poller derives docs_only from a job it can already see, and only a marker
# that actually RAN and SUCCEEDED relaxes anything -- absent/pending/skipped/
# cancelled/failed all mean "not docs-only", so the mechanism is fail-closed by
# construction, not by an added guard.
# --------------------------------------------------------------------------- #


def test_docs_only_tier_is_subset_of_strict_gates() -> None:
    """A tier member must stay STRICT so it is only ever CONDITIONALLY relaxed.

    If a name were dropped from STRICT_GATE_JOBS while staying in the tier it
    would become permanently skippable on every diff — the exact silent-bypass
    shape this design exists to avoid.
    """

    assert set(DOCS_ONLY_SKIPPABLE_GATE_JOBS) <= set(STRICT_GATE_JOBS)
    assert not (set(DOCS_ONLY_SKIPPABLE_GATE_JOBS) & set(SKIPPABLE_GATE_JOBS))


def test_docs_only_marker_success_admits_tier_skip() -> None:
    """Marker ran and succeeded => a tier gate's `skipped` is legitimate."""

    jobs = _healthy_jobs()
    jobs = [
        _job(j["name"], conclusion="skipped")  # type: ignore[arg-type]
        if j["name"] in DOCS_ONLY_SKIPPABLE_GATE_JOBS
        else j
        for j in jobs
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, conclusion="success"))
    code, report = evaluate(jobs)
    assert code == EXIT_SUCCESS, report


def test_docs_only_marker_absent_keeps_tier_strict() -> None:
    """No marker at all => the tier is strict, a `skipped` fails closed.

    This is the default on every ordinary code PR: the marker job's own `if:`
    evaluates false, GitHub records it `skipped` or omits it, and nothing is
    relaxed.
    """

    jobs = _healthy_jobs()
    jobs = [
        _job(j["name"], conclusion="skipped")  # type: ignore[arg-type]
        if j["name"] in DOCS_ONLY_SKIPPABLE_GATE_JOBS
        else j
        for j in jobs
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_docs_only_marker_skipped_keeps_tier_strict() -> None:
    """A `skipped` marker is NOT the docs-only signal — only `success` is."""

    jobs = _healthy_jobs()
    jobs = [
        _job(j["name"], conclusion="skipped")  # type: ignore[arg-type]
        if j["name"] in DOCS_ONLY_SKIPPABLE_GATE_JOBS
        else j
        for j in jobs
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, conclusion="skipped"))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending"])
def test_docs_only_marker_pending_keeps_tier_pending(status: str) -> None:
    """A skipped tier gate waits for the marker without turning green."""

    jobs = _healthy_jobs()
    jobs = [
        _job(j["name"], conclusion="skipped")  # type: ignore[arg-type]
        if j["name"] in DOCS_ONLY_SKIPPABLE_GATE_JOBS
        else j
        for j in jobs
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, status=status, conclusion=None))
    code, report = evaluate(jobs)
    assert code == EXIT_PENDING, report


@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_docs_only_marker_pending_never_defers_tier_failure(conclusion: str) -> None:
    """A real tier failure remains terminal while classification is in flight."""

    tier = DOCS_ONLY_SKIPPABLE_GATE_JOBS[0]
    jobs = [
        _job(tier, conclusion=conclusion) if j["name"] == tier else j
        for j in _healthy_jobs()
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, status="in_progress", conclusion=None))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_docs_only_marker_pending_never_defers_non_tier_skip() -> None:
    """Only the conditional tier waits; an unrelated strict skip fails."""

    non_tier = next(
        g for g in STRICT_GATE_JOBS if g not in DOCS_ONLY_SKIPPABLE_GATE_JOBS
    )
    jobs = [
        _job(str(j["name"]), conclusion="skipped")
        if j["name"] in (*DOCS_ONLY_SKIPPABLE_GATE_JOBS, non_tier)
        else j
        for j in _healthy_jobs()
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, status="in_progress", conclusion=None))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report
    assert non_tier in report


@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("success", EXIT_SUCCESS),
        ("skipped", EXIT_FAILURE),
        ("failure", EXIT_FAILURE),
        ("cancelled", EXIT_FAILURE),
    ],
)
def test_docs_only_marker_resolves_pending_tier_skip(
    conclusion: str, expected: int
) -> None:
    """The next snapshot admits a skip only after marker success."""

    jobs = [
        _job(str(j["name"]), conclusion="skipped")
        if j["name"] in DOCS_ONLY_SKIPPABLE_GATE_JOBS
        else j
        for j in _healthy_jobs()
    ]
    marker = _job(DOCS_ONLY_MARKER_JOB, status="in_progress", conclusion=None)
    jobs.append(marker)
    code, report = evaluate(jobs)
    assert code == EXIT_PENDING, report
    marker.update(status="completed", conclusion=conclusion)
    code, report = evaluate(jobs)
    assert code == expected, report


def test_docs_only_marker_stuck_in_flight_never_reaches_success() -> None:
    """A marker that never completes holds PENDING on every poll, never SUCCESS.

    The poller's deadline converts a sustained PENDING to FAILURE, so a stuck
    marker fails closed instead of admitting the skipped tier.
    """

    tier = DOCS_ONLY_SKIPPABLE_GATE_JOBS[0]
    jobs = [
        _job(tier, conclusion="skipped") if j["name"] == tier else j
        for j in _healthy_jobs()
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, status="in_progress", conclusion=None))
    for _ in range(3):
        code, report = evaluate(jobs)
        assert code == EXIT_PENDING, report
        assert tier in report


def test_docs_only_marker_pending_yields_to_a_real_failure() -> None:
    """A proven failure elsewhere is terminal even while a tier skip waits."""

    tier = DOCS_ONLY_SKIPPABLE_GATE_JOBS[0]
    failing = next(g for g in STRICT_GATE_JOBS if g != tier)
    jobs = [
        _job(tier, conclusion="skipped")
        if j["name"] == tier
        else _job(failing, conclusion="failure")
        if j["name"] == failing
        else j
        for j in _healthy_jobs()
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, status="in_progress", conclusion=None))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report
    assert failing in report


def test_docs_only_marker_does_not_relax_non_tier_strict_gate() -> None:
    """The relaxation is per-name, not a blanket `|| skipped` (cf. OMN-15315).

    A docs-only diff still requires every gate outside the tier to be exactly
    `success` — that is what keeps the doc/contract/evidence gates running,
    which is the half of the operator ruling that is NOT about saving minutes.
    """

    non_tier = next(
        g for g in STRICT_GATE_JOBS if g not in DOCS_ONLY_SKIPPABLE_GATE_JOBS
    )
    jobs = _healthy_jobs()
    jobs = [
        _job(non_tier, conclusion="skipped") if j["name"] == non_tier else j
        for j in jobs
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, conclusion="success"))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report
    assert non_tier in report


def test_docs_only_marker_never_admits_tier_failure() -> None:
    """Docs-only widens the accepted set to {success, skipped} — never further.

    A tier job that RAN and FAILED on a docs-only diff is a real signal (e.g.
    the sweep script itself broke) and must still fail the gate.
    """

    tier = DOCS_ONLY_SKIPPABLE_GATE_JOBS[0]
    jobs = _healthy_jobs()
    jobs = [_job(tier, conclusion="failure") if j["name"] == tier else j for j in jobs]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, conclusion="success"))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_docs_only_marker_cancelled_never_admits_tier_skip() -> None:
    """A cancelled marker (timeout / runner loss) is not a docs-only proof."""

    jobs = _healthy_jobs()
    jobs = [
        _job(j["name"], conclusion="skipped")  # type: ignore[arg-type]
        if j["name"] in DOCS_ONLY_SKIPPABLE_GATE_JOBS
        else j
        for j in jobs
    ]
    jobs.append(_job(DOCS_ONLY_MARKER_JOB, conclusion="cancelled"))
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report


def test_docs_only_marker_job_exists_and_is_zone_filter_gated() -> None:
    """The marker's authority is `zone-filter`, nothing else.

    Pinning the `if:` here is what stops the marker degrading into a
    hand-settable bit: it may only succeed when the reusable zone-filter
    classified every changed path as DOCS.
    """

    jobs = _ci_jobs()
    assert "docs-only-marker" in jobs, sorted(jobs)
    marker = jobs["docs-only-marker"]
    assert str(marker.get("name")) == DOCS_ONLY_MARKER_JOB
    needs = marker.get("needs")
    needs_list = [needs] if isinstance(needs, str) else list(needs or [])
    assert "zone-filter" in needs_list, needs_list
    if_expr = str(marker.get("if", ""))
    assert "needs.zone-filter.outputs.docs_only" in if_expr, if_expr
    assert "== 'true'" in if_expr, if_expr


def test_docs_only_tier_jobs_are_zone_filter_gated_in_ci_yml() -> None:
    """Every tier member must actually be able to skip, or the tier is a lie."""

    jobs = _ci_jobs()
    by_display = {
        str(defn.get("name", key)): (key, defn)
        for key, defn in jobs.items()
        if isinstance(defn, dict)
    }
    for display in DOCS_ONLY_SKIPPABLE_GATE_JOBS:
        assert display in by_display, f"{display!r} not found in ci.yml"
        key, defn = by_display[display]
        if_expr = str(defn.get("if", ""))
        assert "needs.zone-filter.outputs.docs_only != 'true'" in if_expr, (
            f"{key} is in the docs-only tier but its `if:` does not gate on "
            f"docs_only: {if_expr!r}"
        )
        needs = defn.get("needs")
        needs_list = [needs] if isinstance(needs, str) else list(needs or [])
        assert "zone-filter" in needs_list, f"{key} needs: {needs_list}"


def test_ci_summary_reads_no_needs_result_or_output() -> None:
    """`needs` may order the poller's start and must decide nothing (OMN-27865).

    The verdict comes from the jobs list, where the marker job carries the
    docs-only bit. A `needs.*` expression in the job would be a second authority.
    """

    assert "needs." not in json.dumps(
        {k: v for k, v in _ci_jobs()["ci-summary"].items() if k != "needs"}
    )


def test_draft_gate_still_fails_closed_without_marker() -> None:
    """OMN-16217 regression guard.

    A DRAFT dev-targeting PR skips `Coverage Sweep Gate` via its draft clause.
    That PR is not docs-only, so no marker succeeds, and CI Summary must still
    read RED — never green-by-skip.
    """

    jobs = _healthy_jobs()
    jobs = [
        _job("Coverage Sweep Gate", conclusion="skipped")
        if j["name"] == "Coverage Sweep Gate"
        else j
        for j in jobs
    ]
    code, report = evaluate(jobs)
    assert code == EXIT_FAILURE, report
    assert "Coverage Sweep Gate" in report


# --------------------------------------------------------------------------- #
# OMN-18062 -- a `skipped` row that lands on a head SHA which already carries a
# non-skipped row for the same context name is a RE-TRIGGER ARTIFACT, not a
# verdict about that head.
#
# Live shape being pinned (onex_change_control#8709, 2026-09-08): `gh pr edit`
# fired a second `guards.yml` `pull_request` run with `action == "edited"`;
# `dep-provenance-gate`'s `if:` admits only
# ["opened","synchronize","reopened","ready_for_review"], so that run SKIPPED it
# and GitHub wrote a fresh `skipped` check-run onto the unchanged head 64
# seconds after the same job reported `success`. `CI Summary` read the newest
# row and failed closed; a re-run could not clear it, only a new head SHA.
#
# This repo is exposed through the same door: call-reject-skip.yml,
# pr-title-check.yml, main-target-guard.yml and non-dev-base-guard.yml all
# carry `edited` in their pull_request `types:`.
#
# Every relaxation below is paired with a positive control that must STILL fail.
# --------------------------------------------------------------------------- #

_SKIP_T0 = "2026-09-08T20:47:00Z"
_SKIP_T0_PLUS_64 = "2026-09-08T20:48:04Z"


def _rows_with_second(
    target: str, conclusion: str | None, *, status: str = "completed"
) -> list[dict[str, object]]:
    """Healthy rows, with `target` at t0 and a SECOND `target` row at t0+64s."""

    runs = [
        _check_run(r["name"], started_at=_SKIP_T0)  # type: ignore[arg-type]
        if r["name"] == target
        else r
        for r in _healthy_check_runs()
    ]
    runs.append(
        _check_run(
            target, status=status, conclusion=conclusion, started_at=_SKIP_T0_PLUS_64
        )
    )
    return runs


def test_skip_after_success_on_same_head_is_not_a_regression() -> None:
    """RED CONTROL (OMN-18062): success at t0, skipped at t0+64s, same head."""

    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = _rows_with_second(target, "skipped")
    assert dedup_latest_check_runs(runs)[target].conclusion == "success"
    code, report = evaluate_external(runs)
    assert code == EXIT_SUCCESS, report


def test_failure_after_success_on_same_head_still_fails() -> None:
    """POSITIVE CONTROL: a real verdict at t0+64s still wins on recency."""

    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = _rows_with_second(target, "failure")
    assert dedup_latest_check_runs(runs)[target].conclusion == "failure"
    code, report = evaluate_external(runs)
    assert code == EXIT_FAILURE, report
    assert target in report


def test_skipped_with_no_prior_conclusion_still_fails() -> None:
    """POSITIVE CONTROL: a name whose ONLY row is `skipped` fails closed."""

    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = [r for r in _healthy_check_runs() if r["name"] != target]
    runs.append(_check_run(target, conclusion="skipped", started_at=_SKIP_T0_PLUS_64))
    code, report = evaluate_external(runs)
    assert code == EXIT_FAILURE, report
    assert target in report


def test_in_progress_after_success_is_still_pending() -> None:
    """POSITIVE CONTROL: a live re-run stays PENDING, never stale-green."""

    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = _rows_with_second(target, None, status="in_progress")
    code, report = evaluate_external(runs)
    assert code == EXIT_PENDING, report
    assert target in report


def test_drop_superseded_skips_is_per_name() -> None:
    """A non-skipped row for one name cannot clear a skip on another."""

    rows = [
        _check_run("a", conclusion="success"),
        _check_run("b", conclusion="skipped"),
    ]
    assert drop_superseded_skips(rows) == rows


_MATRIX_JOB = "CodeQL Security Analysis"
_MATRIX_LEG = f"{_MATRIX_JOB} (python)"
_SECURITY_SCANNING = 257507947


def _run_row(
    name: str, run_id: int, job_id: int, *, conclusion: str, completed_at: str = ""
) -> dict[str, object]:
    return {
        **_check_run(name, conclusion=conclusion),
        "id": job_id,
        "completed_at": completed_at,
        "html_url": f"https://github.com/o/r/actions/runs/{run_id}/job/{job_id}",
    }


def _runs(*ids: int, workflow_id: int = _SECURITY_SCANNING) -> list[dict[str, object]]:
    return [{"id": i, "workflow_id": workflow_id, "event": "pull_request"} for i in ids]


@pytest.mark.parametrize(
    ("leg", "expected"),
    [("success", EXIT_SUCCESS), ("failure", EXIT_FAILURE)],
)
def test_skipped_matrix_caller_is_superseded_by_its_leg(
    leg: str, expected: int
) -> None:
    """omnimarket#9885: a draft-time skip of the matrix job must not outlive its leg."""

    rows = [
        _run_row(_MATRIX_JOB, 1, 10, conclusion="skipped"),
        _run_row(_MATRIX_LEG, 2, 20, conclusion=leg),
    ]
    assert drop_superseded_skips(rows, _runs(1, 2)) == rows[1:]
    code, report = evaluate_external_sweep(rows, expected=(), workflow_runs=_runs(1, 2))
    assert code == expected, report


@pytest.mark.parametrize(
    "workflow_runs",
    [_runs(1) + _runs(2, workflow_id=1), _runs(1), _runs(2), [], None],
    ids=["other-workflow", "leg-unread", "skip-unread", "none-read", "no-index"],
)
def test_skipped_matrix_caller_stands_beside_a_leg_of_another_workflow(
    workflow_runs: list[dict[str, object]] | None,
) -> None:
    """A leg speaks only for its own workflow; an unread workflow speaks for none."""

    rows = [
        _run_row(_MATRIX_JOB, 1, 10, conclusion="skipped"),
        _run_row(_MATRIX_LEG, 2, 20, conclusion="success"),
    ]
    code, report = evaluate_external_sweep(
        rows, expected=(), workflow_runs=workflow_runs
    )
    assert code == EXIT_FAILURE, report
    assert f"{_MATRIX_JOB} (skipped)" in report


@pytest.mark.parametrize(
    "rows",
    [
        [_check_run("CodeQL Security Analysis", conclusion="skipped")],
        [
            _check_run("lint", conclusion="skipped"),
            _check_run("lint (shadow)", conclusion="success"),
        ],
    ],
    ids=["codeql-no-leg", "shadow-is-not-a-leg"],
)
def test_skipped_matrix_caller_still_stands_without_a_declared_leg(
    rows: list[dict[str, object]],
) -> None:
    assert drop_superseded_skips(rows) == rows


# Security Scanning rows recorded from five pull request heads on 2 January: the
# run ids, job ids, conclusions and completion times are as GitHub wrote them.
# On #9937 and #9909 the draft-event run was cancelled and wrote no job.
_RECORDED_MATRIX_HEADS: dict[str, tuple[list[dict[str, object]], tuple[int, ...]]] = {
    "9886": (
        [
            _run_row(
                _MATRIX_JOB,
                53218977844,
                164804958035,
                conclusion="skipped",
                completed_at="2027-01-01T23:52:05Z",
            ),
            _run_row(_MATRIX_LEG, 53218991596, 164804904796, conclusion="success"),
        ],
        (53218977844, 53218991596),
    ),
    "9962": (
        [
            _run_row(
                _MATRIX_JOB,
                53209848602,
                164776004728,
                conclusion="skipped",
                completed_at="2027-01-01T22:32:04Z",
            ),
            _run_row(_MATRIX_LEG, 53209862969, 164792820156, conclusion="success"),
        ],
        (53209848602, 53209862969),
    ),
    "9937": (
        [_run_row(_MATRIX_LEG, 53218596813, 164803706614, conclusion="success")],
        (53218583031, 53218596813),
    ),
    "9909": (
        [_run_row(_MATRIX_LEG, 53218667416, 164803927649, conclusion="success")],
        (53218652808, 53218667416),
    ),
    "9439": (
        [
            _run_row(
                _MATRIX_JOB,
                53128452919,
                164519296557,
                conclusion="skipped",
                completed_at="2027-01-01T10:55:02Z",
            ),
            _run_row(_MATRIX_LEG, 53218562688, 164803557177, conclusion="success"),
        ],
        (53128452919, 53218562688),
    ),
}


@pytest.mark.parametrize("pr", sorted(_RECORDED_MATRIX_HEADS))
def test_skipped_matrix_caller_recorded_head_passes(pr: str) -> None:
    rows, run_ids = _RECORDED_MATRIX_HEADS[pr]
    code, report = evaluate_external_sweep(
        rows, expected=(), workflow_runs=_runs(*run_ids)
    )
    assert code == EXIT_SUCCESS, report


@pytest.mark.parametrize("pr", sorted(_RECORDED_MATRIX_HEADS))
def test_skipped_matrix_caller_recorded_head_with_a_red_leg_fails(pr: str) -> None:
    rows, run_ids = _RECORDED_MATRIX_HEADS[pr]
    red = [
        {**r, "conclusion": "failure"} if r["name"] == _MATRIX_LEG else r for r in rows
    ]
    code, report = evaluate_external_sweep(
        red, expected=(), workflow_runs=_runs(*run_ids)
    )
    assert code == EXIT_FAILURE, report
    assert f"{_MATRIX_LEG} (failure)" in report


# --------------------------------------------------------------------------- #
# OMN-18062 follow-up -- the head SHA partitions supersession.
#
# The original fix keyed `drop_superseded_skips` on the context NAME alone. A
# `success` recorded on head A would then clear a `skipped` recorded on head B,
# re-opening the skip-as-pass vector (OMN-15057 / OMN-14854) on the head
# actually being gated. That is unreachable through the sanctioned caller --
# it fetches `commits/{sha}/check-runs` for ONE head -- but the safety rested
# on convention. These tests make it a property of the function.
# --------------------------------------------------------------------------- #

_HEAD_A = "a" * 40
_HEAD_B = "b" * 40


def _on_head(row: dict[str, object], head_sha: str) -> dict[str, object]:
    """Stamp a check-run fixture row with the head SHA it is a verdict about.

    Kept separate from `_check_run` so every test predating this guard keeps
    producing rows with no `head_sha` key -- the payload shape the partition
    must stay backward-compatible with.
    """

    return {**row, "head_sha": head_sha}


def test_skip_on_a_different_head_is_not_superseded() -> None:
    """RED: success@headA + skipped@headB must FAIL, not resolve to success."""

    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = [_on_head(r, _HEAD_A) for r in _healthy_check_runs()]
    runs.append(
        _on_head(
            _check_run(target, conclusion="skipped", started_at=_SKIP_T0_PLUS_64),
            _HEAD_B,
        )
    )
    assert len(drop_superseded_skips(runs)) == len(runs)
    assert dedup_latest_check_runs(runs)[target].conclusion == "skipped"
    code, report = evaluate_external(runs)
    assert code == EXIT_FAILURE, report
    assert target in report


def test_same_head_supersession_still_works_with_head_shas_present() -> None:
    """POSITIVE CONTROL: the partition does not break the fix it guards."""

    target = EXPECTED_EXTERNAL_CONTEXTS[0]
    runs = [_on_head(r, _HEAD_A) for r in _healthy_check_runs()]
    runs.append(
        _on_head(
            _check_run(target, conclusion="skipped", started_at=_SKIP_T0_PLUS_64),
            _HEAD_A,
        )
    )
    assert dedup_latest_check_runs(runs)[target].conclusion == "success"
    code, report = evaluate_external(runs)
    assert code == EXIT_SUCCESS, report


def test_rows_without_a_head_sha_still_supersede() -> None:
    """POSITIVE CONTROL: rows carrying no `head_sha` share one partition, so a
    payload without head SHAs behaves exactly as it did before this guard."""

    rows = [
        _check_run("x", conclusion="success"),
        _check_run("x", conclusion="skipped", started_at=_SKIP_T0_PLUS_64),
    ]
    assert [r["conclusion"] for r in drop_superseded_skips(rows)] == ["success"]


class TestExternalDefaultDenySweep:
    """OMN-17427: every unaccounted external row reaches the merge verdict."""

    NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)

    @pytest.mark.parametrize(
        "conclusion",
        [
            "failure",
            "skipped",
            "cancelled",
            "neutral",
            "timed_out",
            "action_required",
            "startup_failure",
            "stale",
            None,
        ],
    )
    def test_only_success_passes(self, conclusion: str | None) -> None:
        assert frozenset({"success"}) == gate.SWEEP_GOOD_CONCLUSIONS
        row = _check_run("Unregistered Gate", conclusion=conclusion)
        code, report = gate.evaluate_external_sweep([row], now=self.NOW)
        assert code == EXIT_FAILURE, report
        reason = (
            "cancelled_without_replacement"
            if conclusion == "cancelled"
            else str(conclusion)
        )
        assert f"Unregistered Gate ({reason}" in report
        row["conclusion"] = "success"
        code, report = gate.evaluate_external_sweep([row], now=self.NOW)
        assert code == EXIT_SUCCESS, report
        assert "1 unregistered context(s) judged" in report

    @pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending"])
    def test_running_rows_hold_pending_until_success(self, status: str) -> None:
        row = _check_run("Unregistered Gate", status=status, conclusion=None)
        code, report = gate.evaluate_external_sweep([row], now=self.NOW)
        assert code == EXIT_PENDING, report
        assert (
            "external sweep rows still running (PENDING, re-polled): Unregistered Gate"
            in report
        )
        row.update(status="completed", conclusion="success")
        assert gate.evaluate_external_sweep([row], now=self.NOW)[0] == EXIT_SUCCESS

    @pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure"])
    def test_grace_is_pending_then_fails_and_requires_a_clock(
        self, conclusion: str
    ) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion=conclusion),
            "completed_at": "2026-10-17T11:59:30Z",
        }
        code, report = gate.evaluate_external_sweep([row], now=self.NOW)
        assert code == EXIT_PENDING, report
        assert "external sweep rows awaiting an automatic replacement" in report
        for observation in [None, self.NOW + timedelta(days=1)]:
            code, report = gate.evaluate_external_sweep([row], now=observation)
            assert code == EXIT_FAILURE, report
            if conclusion == "cancelled":
                assert "cancelled_without_replacement" in report
                assert "re-run" in report

    def test_skip_supersession_and_local_latest_wins_policy(self) -> None:
        original = _check_run("Unregistered Gate", started_at="2026-10-16T12:00:00Z")
        for conclusion, expected in [
            ("skipped", EXIT_SUCCESS),
            ("failure", EXIT_FAILURE),
            ("cancelled", EXIT_FAILURE),
            (None, EXIT_PENDING),
        ]:
            newer = _check_run(
                "Unregistered Gate",
                conclusion=conclusion,
                status="in_progress" if conclusion is None else "completed",
                started_at="2026-10-16T12:01:00Z",
            )
            assert (
                gate.evaluate_external_sweep([original, newer], now=self.NOW)[0]
                == expected
            )
        original["id"] = 2
        tied_red = {**original, "id": 1, "conclusion": "failure"}
        for rows in [[original, tied_red], [tied_red, original]]:
            assert gate.evaluate_external_sweep(rows, now=self.NOW)[0] == EXIT_FAILURE
        tied_red["started_at"] = "2026-10-15T12:00:00Z"
        assert (
            gate.evaluate_external_sweep([original, tied_red], now=self.NOW)[0]
            == EXIT_SUCCESS
        )

    def test_accounted_names_and_own_run_id_are_not_double_judged(self) -> None:
        rows = [
            *_healthy_check_runs(),
            _check_run("Own Skippable", conclusion="skipped"),
            _check_run(SELF_JOB_NAME, status="in_progress", conclusion=None),
            *[_check_run(n, conclusion="failure") for n in SOFT_ALLOWLIST],
            {
                **_check_run("Late Own Job", conclusion="skipped"),
                "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/42/job/9",
            },
        ]
        kwargs = {
            "in_run_names": frozenset({"Own Skippable"}),
            "own_run_ids": frozenset({42}),
        }
        code, report = gate.evaluate_external_sweep(rows, now=self.NOW, **kwargs)
        assert code == EXIT_SUCCESS, report
        assert "0 unregistered context(s) judged" in report
        rows.append(_check_run("Unregistered Gate", conclusion="failure"))
        assert (
            gate.evaluate_external_sweep(rows, now=self.NOW, **kwargs)[0]
            == EXIT_FAILURE
        )

    def test_asserted_context_set_is_event_specific(self) -> None:
        name = "repo-evidence / dod-verify"
        row = _check_run(name, conclusion="failure")
        assert gate.evaluate_external_sweep([row], now=self.NOW)[0] == EXIT_SUCCESS
        code, report = gate.evaluate_external_sweep(
            [row], expected=gate.expected_external_contexts("merge_group"), now=self.NOW
        )
        assert code == EXIT_FAILURE, report
        assert name in report

    def test_sweep_runs_for_pull_request_events(self) -> None:
        event = "pull_request"
        row = _check_run("Unregistered Gate", conclusion="failure")
        assert (
            gate.evaluate_external_sweep([row], event=event, now=self.NOW)[0]
            == EXIT_FAILURE
        )
        row["conclusion"] = "success"
        assert (
            gate.evaluate_external_sweep([row], event=event, now=self.NOW)[0]
            == EXIT_SUCCESS
        )

    @pytest.mark.parametrize(
        "event", ["push", "schedule", "workflow_dispatch", "merge_group"]
    )
    def test_non_admission_poller_does_not_sweep(self, event: str) -> None:
        row = _check_run("Unregistered Gate", conclusion="failure")
        assert (
            gate.evaluate_external_sweep([row], event=event, now=self.NOW)[0]
            == EXIT_SUCCESS
        )
        assert (
            gate.evaluate_external_sweep([row], event="pull_request", now=self.NOW)[0]
            == EXIT_FAILURE
        )

    @pytest.mark.parametrize("event", sorted(gate.SWEEP_NON_PR_EVENTS))
    def test_only_known_non_pr_row_events_are_exempt(self, event: str) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion="failure"),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/777/job/9",
        }
        runs = [{"id": 777, "event": event}]
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_SUCCESS
        )
        runs[0]["event"] = "pull_request"
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_FAILURE
        )

    @pytest.mark.parametrize("provenance", ["app", "absent", "bad_url", "no_index"])
    def test_unknown_provenance_is_swept(self, provenance: str) -> None:
        row = _check_run("Unregistered Gate", conclusion="failure")
        if provenance != "app":
            row["details_url"] = (
                "unparseable"
                if provenance == "bad_url"
                else "https://github.com/OmniNode-ai/omnimarket/actions/runs/888/job/9"
            )
        runs = None if provenance == "no_index" else [{"id": 777, "event": "schedule"}]
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_FAILURE
        )
        row["conclusion"] = "success"
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_SUCCESS
        )

    @pytest.mark.parametrize("event", ["pull_request_target", "check_run", "new_event"])
    def test_unlisted_row_events_are_swept(self, event: str) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion="failure"),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/777/job/9",
        }
        runs = [{"id": 777, "event": event}]
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_FAILURE
        )
        row["conclusion"] = "success"
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_SUCCESS
        )

    def test_event_index_uses_existing_url_provenance(self) -> None:
        events = gate.check_run_event_index(
            [
                {"id": "42", "event": "push"},
                {"id": 0, "event": "push"},
                {"id": "bad", "event": "push"},
                {"id": 43},
            ]
        )
        assert events == {42: "push"}
        for key in ["html_url", "details_url"]:
            row = {
                key: "https://github.com/OmniNode-ai/omnimarket/actions/runs/42/job/9"
            }
            assert gate.resolve_check_run_event(row, events) == "push"
        assert gate.resolve_check_run_event({}, events) is None
        assert gate.check_run_event_index(None) == {}

    @pytest.mark.parametrize("source", ["suite_run", "suite_id"])
    def test_check_suite_run_id_establishes_provenance(self, source: str) -> None:
        row = _check_run("Unregistered Gate", conclusion="failure")
        if source == "suite_run":
            row["check_suite"] = {"workflow_run": {"id": "42"}}
        else:
            row["check_suite"] = {"workflow_run_id": 42}
        assert gate.check_run_workflow_run_id(row) == 42
        assert gate.evaluate_external_sweep([row], now=self.NOW)[0] == EXIT_FAILURE
        assert (
            gate.evaluate_external_sweep(
                [row], workflow_runs=[{"id": 42, "event": "push"}], now=self.NOW
            )[0]
            == EXIT_SUCCESS
        )
        row["check_suite"] = {"workflow_run_id": "bad"}
        assert gate.check_run_workflow_run_id(row) is None

    def test_scope_before_dedup_so_push_cannot_hide_pr_failure(self) -> None:
        pr = {
            **_check_run(
                "Shared Gate", conclusion="failure", started_at="2026-10-16T12:00:00Z"
            ),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/7/job/9",
        }
        push = {
            **_check_run("Shared Gate", started_at="2026-10-16T12:01:00Z"),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/8/job/9",
        }
        runs = [{"id": 7, "event": "pull_request"}, {"id": 8, "event": "push"}]
        assert (
            gate.evaluate_external_sweep([pr, push], workflow_runs=runs, now=self.NOW)[
                0
            ]
            == EXIT_FAILURE
        )
        pr["conclusion"] = "success"
        assert (
            gate.evaluate_external_sweep([pr, push], workflow_runs=runs, now=self.NOW)[
                0
            ]
            == EXIT_SUCCESS
        )

    @pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "failure"])
    @pytest.mark.parametrize("same_run", [False, True])
    def test_existing_replacement_hold_then_settled_failure(
        self, conclusion: str, same_run: bool
    ) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion=conclusion),
            "completed_at": "2026-10-16T12:00:00Z",
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/7/job/9",
        }
        own = {
            "id": 7,
            "workflow_id": 42,
            "event": "pull_request",
            "status": "completed",
        }
        newer = {**own, "id": 8, "status": "queued"}
        if same_run:
            own.update(status="in_progress", run_started_at="2026-10-17T11:59:30Z")
        runs = [own] if same_run else [own, newer]
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_PENDING
        )
        for run in runs:
            run["status"] = "completed"
        assert (
            gate.evaluate_external_sweep([row], workflow_runs=runs, now=self.NOW)[0]
            == EXIT_FAILURE
        )

    def test_failure_beats_running(self) -> None:
        rows = [
            _check_run("Running Gate", status="in_progress", conclusion=None),
            _check_run("Red Gate", conclusion="failure"),
        ]
        code, report = gate.evaluate_external_sweep(rows, now=self.NOW)
        assert code == EXIT_FAILURE, report
        assert "Red Gate (failure)" in report
        assert "still running (PENDING, re-polled): Running Gate" in report
        rows[1]["conclusion"] = "success"
        assert gate.evaluate_external_sweep(rows, now=self.NOW)[0] == EXIT_PENDING

    def test_fetch_failure_is_unobserved_not_an_empty_success(self) -> None:
        code, report = gate.evaluate_external_sweep(None, now=self.NOW)
        assert code == EXIT_PENDING, report
        assert "unobserved" in report
        assert gate.evaluate_external_sweep([], now=self.NOW)[0] == EXIT_SUCCESS


class TestExternalSweepExclusions:
    """OMN-17427: every exception is bounded, validated and reported."""

    NOW = datetime(2026, 10, 17, 12, tzinfo=UTC)

    @staticmethod
    def _entry() -> gate.SweepExclusion:
        return gate.SweepExclusion(
            "Owned exception", "OMN-17427", "2026-10-17", "2026-12-20"
        )

    def test_registry_has_exactly_measured_valid_entries(self) -> None:
        shipped = gate.load_resolved_registry(gate.REGISTRY_FILE)[0]
        # OMN-27971: the two entries that expired 2026-12-20 (the AC1 PostgreSQL 16
        # proof row and the auto-tag row) are deleted, not renewed. The workflows
        # that produced those skipped rows no longer produce them, so nothing is
        # excluded and every unregistered row is judged.
        assert set(shipped) == set()
        assert gate.validate_sweep_exclusions(shipped) == []
        active, expired = gate.active_sweep_exclusions(shipped, now=self.NOW)
        assert active == frozenset(shipped)
        assert expired == ()
        assert not active.intersection(EXPECTED_EXTERNAL_CONTEXTS)
        # OMN-23029: the shape of every entry is pinned, not the literal values of
        # whichever entries happen to be shipped. Pinning ticket, added and expires
        # to one tuple made the registry unextendable: a second owner's exception
        # could not be added without editing an assertion that was never about it.
        # What must hold of EVERY entry is that it is reasoned, carries a real
        # ticket, is dated, and expires after it was added.
        for name, entry in shipped.items():
            assert entry.reason.strip(), name
            assert gate._SWEEP_TICKET_RE.match(entry.ticket), (name, entry.ticket)
            assert gate._SWEEP_DATE_RE.match(entry.added), (name, entry.added)
            assert gate._SWEEP_DATE_RE.match(entry.expires), (name, entry.expires)
            assert entry.expires > entry.added, (name, entry.added, entry.expires)
        with pytest.raises(FrozenInstanceError):
            self._entry().reason = "changed"

    @pytest.mark.parametrize(
        "name", ["AC1 exact revision row on PostgreSQL 16", "auto-tag"]
    )
    def test_a_skipped_row_of_a_retired_exclusion_is_swept(self, name: str) -> None:
        # OMN-27971: the sweep judges only success. With the dated entries deleted a
        # skipped row under either name reads red, so the workflows must not emit one.
        rows = [_check_run(name, conclusion="skipped")]
        code, report = gate.evaluate_external_sweep(rows, now=self.NOW)
        assert code == EXIT_FAILURE, report
        assert f"{name} (skipped)" in report
        assert "exclusions applied" not in report

    def test_the_ac1_proof_workflow_is_retired(self) -> None:
        # Its one job ran for PR 3094 only, so every other pull request head carried
        # its skipped row. The real-PostgreSQL proofs run in nightly-full-suite.yml.
        assert not (WORKFLOWS_DIR / "omn20025-ac1-postgres-proof.yml").exists()
        nightly = (WORKFLOWS_DIR / "nightly-full-suite.yml").read_text()
        assert "test_omn20025_" in nightly

    def test_the_auto_tag_jobs_never_skip_on_a_closed_pull_request(self) -> None:
        # A closed pull request that is no release must end its run green, not with a
        # skipped job row the sweep reads as red. The release predicate is decided by
        # a step, and every effect step is gated on that step's output.
        tagging = yaml.safe_load((WORKFLOWS_DIR / "auto-tag-on-merge.yml").read_text())
        assert tagging.get("on", tagging.get(True, {}))["pull_request"]["types"] == [
            "closed"
        ]
        for job_id in ("auto-tag", "reopen-dev"):
            job = tagging["jobs"][job_id]
            assert "if" not in job, job_id
            assert "continue-on-error" not in job, job_id
        decide = tagging["jobs"]["auto-tag"]["steps"][0]
        assert decide["id"] == "release"
        condition = " ".join(decide["env"]["IS_RELEASE_PR"].split())
        assert "github.event.pull_request.merged == true" in condition
        assert "'release'" in condition
        assert "github.event.pull_request.title" in condition
        for job_id, gating in (
            ("auto-tag", "steps.release.outputs.release == 'true'"),
            ("reopen-dev", "needs.auto-tag.outputs.release == 'true'"),
        ):
            steps = tagging["jobs"][job_id]["steps"]
            gated = [s for s in steps if s.get("id") != "release"]
            assert gated, job_id
            for step in gated:
                assert gating in str(step.get("if", "")), (job_id, step)

    @pytest.mark.parametrize(
        ("fields", "fragment"),
        [
            ({"reason": "  "}, "reason is empty"),
            ({"ticket": "no ticket"}, "is not an OMN-<number> reference"),
            ({"ticket": "OMN-17427junk"}, "is not an OMN-<number> reference"),
            ({"added": "soon"}, "added 'soon'"),
            ({"added": "2026-02-30"}, "added '2026-02-30'"),
            ({"expires": ""}, "expires ''"),
            ({"expires": "2026-13-20"}, "expires '2026-13-20'"),
            ({"expires": "2026-10-17"}, "is not after added"),
            ({"expires": "2026-10-16"}, "is not after added"),
            ({"expires": "2027-10-17"}, "exceeds the 90d cap"),
            ({"reason": None}, "reason is empty"),
            ({"ticket": None}, "is not an OMN-<number> reference"),
            ({"added": None}, "not a YYYY-MM-DD date"),
        ],
    )
    def test_malformed_fields_fail_gate(self, fields: dict, fragment: str) -> None:
        entry = replace(self._entry(), **fields)
        findings = gate.validate_sweep_exclusions({"X": entry})
        assert any(fragment in finding for finding in findings), findings
        for rows in [[], None]:
            code, report = gate.evaluate_external_sweep(
                rows, sweep_exclusions={"X": entry}, now=self.NOW
            )
            assert code == EXIT_FAILURE, report
            assert "external sweep exclusion registry REFUSED" in report
            assert fragment in report
        assert (
            gate.evaluate_external_sweep(
                [], sweep_exclusions={"X": self._entry()}, now=self.NOW
            )[0]
            == EXIT_SUCCESS
        )

    def test_wrong_type_is_refused_without_crashing(self) -> None:
        registry = {"X": {"reason": "untyped exception"}}
        assert gate.validate_sweep_exclusions(registry) == [
            "X: not a SweepExclusion instance"
        ]
        code, report = gate.evaluate_external_sweep(
            [], sweep_exclusions=registry, now=self.NOW
        )
        assert code == EXIT_FAILURE, report
        assert "external sweep exclusion registry REFUSED" in report
        assert (
            gate.evaluate_external_sweep([], sweep_exclusions={}, now=self.NOW)[0]
            == EXIT_SUCCESS
        )

    @pytest.mark.parametrize(("days", "valid"), [(90, True), (91, False)])
    def test_window_cap_boundary(self, days: int, valid: bool) -> None:
        assert gate.SWEEP_EXCLUSION_MAX_DAYS == 90
        entry = replace(
            self._entry(), expires=(self.NOW + timedelta(days=days)).date().isoformat()
        )
        assert (not gate.validate_sweep_exclusions({"X": entry})) == valid

    @pytest.mark.parametrize(
        ("observation", "expected"),
        [
            (datetime(2026, 12, 19, 23, 59, 59, tzinfo=UTC), EXIT_SUCCESS),
            (datetime(2026, 12, 20, tzinfo=UTC), EXIT_FAILURE),
            (datetime(2026, 12, 21, tzinfo=UTC), EXIT_FAILURE),
            (None, EXIT_FAILURE),
        ],
    )
    def test_expiry_and_missing_clock_rearm_sweep(
        self, observation: datetime | None, expected: int
    ) -> None:
        rows = [_check_run("Unregistered Gate", conclusion="failure")]
        code, report = gate.evaluate_external_sweep(
            rows, sweep_exclusions={"Unregistered Gate": self._entry()}, now=observation
        )
        assert code == expected, report
        if expected == EXIT_FAILURE:
            assert "EXPIRED (no longer excluding): Unregistered Gate" in report
            assert "Unregistered Gate (failure)" in report
        else:
            assert "exclusions applied: Unregistered Gate" in report

    def test_exclusion_does_not_override_layer_four(self) -> None:
        name = EXPECTED_EXTERNAL_CONTEXTS[0]
        rows = [
            _check_run(n, conclusion="failure" if n == name else "success")
            for n in EXPECTED_EXTERNAL_CONTEXTS
        ]
        assert (
            gate.evaluate_external_sweep(
                rows, sweep_exclusions={name: self._entry()}, now=self.NOW
            )[0]
            == EXIT_SUCCESS
        )
        code, report = evaluate_external(rows, now=self.NOW)
        assert code == EXIT_FAILURE, report
        assert f"external-context failures: {name}" in report


class TestSweepIsWiredIntoProductionPoller:
    """OMN-17427: file fixtures reach layer 5 through the production main()."""

    @staticmethod
    def _main(
        tmp_path: Path,
        rows: object,
        runs: object,
        *,
        event: str = "pull_request",
        extra: tuple[str, ...] = (),
    ) -> int:
        jobs = tmp_path / "jobs.json"
        checks = tmp_path / "check_runs.json"
        workflows = tmp_path / "workflow_runs.json"
        jobs.write_text(json.dumps(_healthy_jobs()), encoding="utf-8")
        checks.write_text(json.dumps({"check_runs": rows}), encoding="utf-8")
        workflows.write_text(json.dumps(runs), encoding="utf-8")
        return gate.main(
            [
                "--jobs-file",
                str(jobs),
                "--check-runs-file",
                str(checks),
                "--head-workflow-runs-file",
                str(workflows),
                "--event",
                event,
                *extra,
            ]
        )

    @pytest.mark.parametrize("wrapped", [False, True])
    @pytest.mark.parametrize("event", ["pull_request"])
    def test_red_pr_check_fails_and_green_or_non_pr_passes(
        self,
        tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
        wrapped: bool,
        event: str,
    ) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion="failure"),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/777/job/9",
        }
        for producer_event, conclusion, expected in [
            ("pull_request", "failure", EXIT_FAILURE),
            ("pull_request", "success", EXIT_SUCCESS),
            ("schedule", "failure", EXIT_SUCCESS),
        ]:
            row["conclusion"] = conclusion
            runs = [{"id": 777, "event": producer_event}]
            code = self._main(
                tmp_path,
                [*_healthy_check_runs(), row],
                {"workflow_runs": runs} if wrapped else runs,
                event=event,
            )
            report = capsys.readouterr().out
            assert code == expected, report
            if expected == EXIT_FAILURE:
                assert "Unregistered Gate (failure)" in report

    @pytest.mark.parametrize("runs", [[{"id": 888, "event": "schedule"}]])
    def test_unusable_index_cannot_exempt_red(
        self, tmp_path: Path, runs: object
    ) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion="failure"),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/777/job/9",
        }
        assert self._main(tmp_path, [*_healthy_check_runs(), row], runs) == EXIT_FAILURE
        row["conclusion"] = "success"
        assert self._main(tmp_path, [*_healthy_check_runs(), row], runs) == EXIT_SUCCESS

    def test_main_passes_clock_for_exclusions_and_grace(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        observation = datetime(2026, 10, 17, 12, tzinfo=UTC)

        class FixedClock(datetime):
            @classmethod
            def now(cls, tz: object = None) -> datetime:
                assert tz is UTC
                return observation

        monkeypatch.setattr(gate, "datetime", FixedClock)
        # OMN-27971: the shipped registry is empty, so this test carries its own dated
        # entry to prove that main() hands the gate a clock.
        entry = {
            "reason": "A dated exception that only this test reads.",
            "ticket": "OMN-27971",
            "added": "2026-10-17",
            "expires": "2026-12-20",
        }
        monkeypatch.setattr(
            gate,
            "REGISTRY_FILE",
            write_resolved(
                tmp_path / "dated_registry.json",
                shipped_request(sweep_exclusions={"Dated Gate": entry}),
            ),
        )
        rows = [*_healthy_check_runs(), _check_run("Dated Gate", conclusion="skipped")]
        assert gate.evaluate_external_sweep(rows)[0] == EXIT_FAILURE
        assert self._main(tmp_path, rows, []) == EXIT_SUCCESS
        row = {
            **_check_run("Unregistered Gate", conclusion="cancelled"),
            "completed_at": "2026-10-17T11:59:30Z",
        }
        rows.append(row)
        assert self._main(tmp_path, rows, []) == EXIT_PENDING
        row["completed_at"] = "2026-10-16T12:00:00Z"
        assert self._main(tmp_path, rows, []) == EXIT_FAILURE

    def test_main_uses_current_run_id_and_jobs_names(self, tmp_path: Path) -> None:
        rows = [
            *_healthy_check_runs(),
            _check_run("Docs-Only Marker (OMN-16662)", conclusion="skipped"),
            {
                **_check_run("Late Own Job", conclusion="skipped"),
                "html_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/42/job/9",
            },
        ]
        jobs = [
            *_healthy_jobs(),
            _job("Docs-Only Marker (OMN-16662)", conclusion="skipped"),
        ]
        assert (
            self._main(tmp_path, rows, [], extra=("--current-run-id", "42"))
            == EXIT_FAILURE
        )
        (tmp_path / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
        args = [
            "--jobs-file",
            str(tmp_path / "jobs.json"),
            "--check-runs-file",
            str(tmp_path / "check_runs.json"),
            "--current-run-id",
            "42",
            "--event",
            "pull_request",
        ]
        assert gate.main(args) == EXIT_SUCCESS
        # OMN-19998: a merge_group run must carry the full 18-split suite.
        queue_jobs = [
            *(j for j in jobs if not str(j["name"]).startswith("Tests (Split ")),
            *(
                _job(f"Tests (Split {i}/18)", conclusion="success")
                for i in range(1, 19)
            ),
        ]
        (tmp_path / "jobs.json").write_text(json.dumps(queue_jobs), encoding="utf-8")
        assert gate.main([*args[:-1], "merge_group"]) == EXIT_SUCCESS
        # One group short, or a complete set of another count, is not the full suite.
        for splits in ([(i, 18) for i in range(1, 18)], [(i, 5) for i in range(1, 6)]):
            short = [
                *(j for j in jobs if not str(j["name"]).startswith("Tests (Split ")),
                *(_job(f"Tests (Split {i}/{n})") for i, n in splits),
            ]
            (tmp_path / "jobs.json").write_text(json.dumps(short), encoding="utf-8")
            assert gate.main([*args[:-1], "merge_group"]) == EXIT_PENDING
        (tmp_path / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
        assert gate.main([*args[:-4], "--event", "pull_request"]) == EXIT_FAILURE

    def test_production_head_index_and_existing_flag_run_sweep(
        self, tmp_path: Path
    ) -> None:
        row = {
            **_check_run("Unregistered Gate", conclusion="failure"),
            "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/777/job/9",
        }
        head = tmp_path / "head_workflow_runs.json"
        head.write_text(
            json.dumps([{"id": 777, "event": "pull_request"}]), encoding="utf-8"
        )
        assert (
            self._main(
                tmp_path,
                [*_healthy_check_runs(), row],
                [{"id": 777, "event": "push"}],
                extra=("--head-workflow-runs-file", str(head)),
            )
            == EXIT_FAILURE
        )
        head.write_text(json.dumps([{"id": 777, "event": "push"}]), encoding="utf-8")
        args = [
            "--jobs-file",
            str(tmp_path / "jobs.json"),
            "--check-runs-file",
            str(tmp_path / "check_runs.json"),
            "--head-workflow-runs-file",
            str(head),
            "--event",
            "pull_request",
        ]
        assert gate.main(args) == EXIT_SUCCESS
        head.unlink()
        assert gate.main(args) == EXIT_FAILURE

    @pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
    def test_non_admission_main_does_not_sweep(
        self, tmp_path: Path, event: str
    ) -> None:
        rows = [
            *_healthy_check_runs(),
            _check_run("Unregistered Gate", conclusion="failure"),
        ]
        assert self._main(tmp_path, rows, [], event=event) == EXIT_SUCCESS
        assert self._main(tmp_path, rows, [], event="pull_request") == EXIT_FAILURE

    @pytest.mark.parametrize(
        "contents", [None, "", "invalid JSON", '{"workflow_runs": "bad"}']
    )
    def test_unreadable_index_still_sweeps(
        self, tmp_path: Path, contents: str | None
    ) -> None:
        rows = [
            *_healthy_check_runs(),
            _check_run("Unregistered Gate", conclusion="failure"),
        ]
        assert self._main(tmp_path, rows, []) == EXIT_FAILURE
        runs = tmp_path / "workflow_runs.json"
        if contents is None:
            runs.unlink()
        else:
            runs.write_text(contents, encoding="utf-8")
        args = [
            "--jobs-file",
            str(tmp_path / "jobs.json"),
            "--check-runs-file",
            str(tmp_path / "check_runs.json"),
            "--head-workflow-runs-file",
            str(runs),
            "--event",
            "pull_request",
        ]
        assert gate.main(args) == EXIT_FAILURE
        rows[-1]["conclusion"] = "success"
        (tmp_path / "check_runs.json").write_text(json.dumps(rows), encoding="utf-8")
        assert gate.main(args) == EXIT_SUCCESS

    def test_main_rejects_malformed_registry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        malformed = tmp_path / "malformed_registry.json"
        malformed.write_text(
            json.dumps(
                {
                    "exclusions": {"X": {"reason": "untyped"}},
                    "check_modes": {},
                    "refusals": [],
                }
            ),
            encoding="utf-8",
        )
        good = gate.REGISTRY_FILE
        monkeypatch.setattr(gate, "REGISTRY_FILE", malformed)
        with pytest.raises(TypeError):
            self._main(tmp_path, _healthy_check_runs(), [])
        monkeypatch.setattr(gate, "REGISTRY_FILE", tmp_path / "absent_registry.json")
        with pytest.raises(FileNotFoundError):
            self._main(tmp_path, _healthy_check_runs(), [])
        monkeypatch.setattr(gate, "REGISTRY_FILE", good)
        assert self._main(tmp_path, _healthy_check_runs(), []) == EXIT_SUCCESS

    def test_main_keeps_unavailable_checks_pending(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        assert self._main(tmp_path, _healthy_check_runs(), []) == EXIT_SUCCESS
        (tmp_path / "check_runs.json").unlink()
        args = [
            "--jobs-file",
            str(tmp_path / "jobs.json"),
            "--check-runs-file",
            str(tmp_path / "check_runs.json"),
            "--event",
            "pull_request",
        ]
        assert gate.main(args) == EXIT_PENDING
        assert "sweep unobserved" in capsys.readouterr().out

    @pytest.mark.parametrize(
        "provenance",
        [
            {"run_id": 42},
            {
                "html_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/42/job/9"
            },
        ],
    )
    def test_main_derives_own_run_id_from_jobs(
        self, tmp_path: Path, provenance: dict[str, object]
    ) -> None:
        rows = [
            *_healthy_check_runs(),
            {
                **_check_run("Late Own Job", conclusion="skipped"),
                "details_url": "https://github.com/OmniNode-ai/omnimarket/actions/runs/42/job/9",
            },
        ]
        assert self._main(tmp_path, rows, []) == EXIT_FAILURE
        jobs = [{**job, **provenance} for job in _healthy_jobs()]
        (tmp_path / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
        assert (
            gate.main(
                [
                    "--jobs-file",
                    str(tmp_path / "jobs.json"),
                    "--check-runs-file",
                    str(tmp_path / "check_runs.json"),
                    "--event",
                    "pull_request",
                ]
            )
            == EXIT_SUCCESS
        )

    def test_existing_workflow_supplies_paginated_head_payloads(self) -> None:
        workflow = yaml.safe_load(CI_WORKFLOW.read_text())
        step = next(
            s["run"]
            for s in workflow["jobs"]["ci-summary"]["steps"]
            if "ci_summary_gate.py --jobs-file" in str(s.get("run", ""))
        )
        for endpoint in [
            "commits/${HEAD_SHA}/check-runs?filter=latest&per_page=100",
            "actions/runs?head_sha=${HEAD_SHA}&per_page=100",
        ]:
            assert "gh api --paginate" in step
            assert endpoint in step
        assert "--check-runs-file check_runs.json" in step
        assert "--head-workflow-runs-file head_workflow_runs.json" in step


# OMN-21588: composed-runtime-boot job is asserted at layer 4 and the sweep event set moved to JSON
COMPOSED_RUNTIME_BOOT_CONTEXT = "composed-runtime-boot (omnimarket on infra)"


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("missing", EXIT_PENDING),
        ("in_progress", EXIT_PENDING),
        ("failure", EXIT_FAILURE),
        ("success", EXIT_SUCCESS),
    ],
)
def test_composed_runtime_boot_context_is_enforced(state: str, expected: int) -> None:
    assert COMPOSED_RUNTIME_BOOT_CONTEXT in EXPECTED_EXTERNAL_CONTEXTS
    producer = gate.EXTERNAL_CONTEXT_PRODUCERS[COMPOSED_RUNTIME_BOOT_CONTEXT]
    assert producer.workflow == "runtime-boot-composed.yml"

    runs = [
        run
        for run in _healthy_check_runs()
        if run["name"] != COMPOSED_RUNTIME_BOOT_CONTEXT
    ]
    if state == "in_progress":
        runs.append(
            _check_run(
                COMPOSED_RUNTIME_BOOT_CONTEXT,
                status="in_progress",
                conclusion=None,
            )
        )
    elif state in ("failure", "success"):
        runs.append(_check_run(COMPOSED_RUNTIME_BOOT_CONTEXT, conclusion=state))

    code, report = evaluate_external(runs)
    assert code == expected, report
    if state == "missing":
        assert COMPOSED_RUNTIME_BOOT_CONTEXT in report


def test_sweep_non_pr_events_are_exactly_the_known_fifteen() -> None:
    expected = frozenset(
        {
            "push",
            "merge_group",
            "schedule",
            "workflow_dispatch",
            "release",
            "deployment",
            "deployment_status",
            "repository_dispatch",
            "create",
            "delete",
            "fork",
            "page_build",
            "public",
            "registry_package",
            "watch",
        }
    )
    assert expected == gate.SWEEP_NON_PR_EVENTS
    assert "pull_request" not in gate.SWEEP_NON_PR_EVENTS
    assert "pull_request_target" not in gate.SWEEP_NON_PR_EVENTS
    assert gate.SWEEP_NON_PR_EVENTS_FILE.name == "ci_summary_sweep_non_pr_events.json"
    assert gate.SWEEP_NON_PR_EVENTS_FILE.exists()


def test_ci_summary_restores_every_gate_data_file_from_the_head() -> None:
    text = CI_WORKFLOW.read_text()
    for filename in (
        "scripts/ci/ci_summary_external_producers.json",
        "scripts/ci/ci_summary_sweep_non_pr_events.json",
        "scripts/ci/ci_summary_rules.json",
    ):
        assert text.count(filename) >= 2, (
            f"{filename} must appear in both the head sparse-checkout "
            "list and the restore cp line"
        )


def test_ci_summary_keeps_registries_from_the_base_sha() -> None:
    # OMN-27658: a PR head must not declare its own sweep exclusion or check mode,
    # so these files are never copied from the head checkout.
    restore_lines = [
        line
        for line in CI_WORKFLOW.read_text().splitlines()
        if line.strip().startswith("run: cp .ci-summary-head/")
    ]
    assert len(restore_lines) == 1
    for filename in (
        "scripts/ci/ci_summary_sweep_exclusions.json",
        "scripts/ci/ci_summary_external_check_modes.contract.json",
        "scripts/ci/ci_summary_external_check_modes.json",
    ):
        assert filename not in restore_lines[0], (
            f"{filename} must stay from the base sha, not the head restore cp line"
        )


# OMN-22126: the prompt cost estimate contract job is asserted at layer 4, so
# the advisory-job gate finds it enforced and the workflow cannot be absent.
PROMPT_COST_CONTEXT = "prompt-cost-estimate-contract"


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("missing", EXIT_PENDING),
        ("failure", EXIT_FAILURE),
        ("success", EXIT_SUCCESS),
    ],
)
def test_prompt_cost_estimate_contract_context_is_enforced(
    state: str, expected: int
) -> None:
    assert PROMPT_COST_CONTEXT in EXPECTED_EXTERNAL_CONTEXTS
    producer = gate.EXTERNAL_CONTEXT_PRODUCERS[PROMPT_COST_CONTEXT]
    assert producer.workflow == "prompt-cost-estimate-contract.yml"

    runs = [run for run in _healthy_check_runs() if run["name"] != PROMPT_COST_CONTEXT]
    if state != "missing":
        runs.append(_check_run(PROMPT_COST_CONTEXT, conclusion=state))

    code, report = evaluate_external(runs)
    assert code == expected, report
    if state == "missing":
        assert PROMPT_COST_CONTEXT in report


def test_prompt_cost_estimate_contract_workflow_reports_on_every_shape() -> None:
    doc = yaml.safe_load(
        (WORKFLOWS_DIR / "prompt-cost-estimate-contract.yml").read_text()
    )
    triggers = _yaml_on_block(doc)
    assert set(triggers) == {"pull_request", "merge_group"}
    # OMN-26815: activity types only; no branch or path filter.
    assert set(triggers["pull_request"]) <= {"types"}
    job = doc["jobs"][PROMPT_COST_CONTEXT]
    assert job["name"] == PROMPT_COST_CONTEXT
    assert job.get("if") in (None, "${{ !github.event.pull_request.draft }}")


# OMN-23505: the gate reads the registries the node resolved and holds no loader of them.

# Code lines (neither blank nor comment) scripts/ci/ci_summary_gate.py held at the
# baselined limit: the file may only shrink.
GATE_BASELINE_CODE_LINES = 1504
REGISTRY_LIST_FILES = (
    "ci_summary_sweep_exclusions",
    "ci_summary_external_check_modes",
)


def _gate_code_lines(source: str) -> int:
    return sum(
        1
        for line in source.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def _registry_loader_sites(source: str) -> list[str]:
    """Names of the strings in ``source`` that point at one of the two list files."""
    return sorted(
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and any(name in node.value for name in REGISTRY_LIST_FILES)
    )


def test_registry_from_node_gate_holds_no_loader_of_the_two_lists() -> None:
    source = Path(gate.__file__).read_text(encoding="utf-8")
    assert _registry_loader_sites(source) == []
    assert _gate_code_lines(source) <= GATE_BASELINE_CODE_LINES


def test_registry_from_node_control_a_loader_in_the_source_is_found() -> None:
    """The detector is not vacuous: a gate that opens either list file is caught."""
    loader = 'raw = json.loads(Path("ci_summary_sweep_exclusions.json").read_text())'
    assert _registry_loader_sites(loader) == ["ci_summary_sweep_exclusions.json"]


def test_registry_from_node_answer_is_what_the_gate_reads(tmp_path: Path) -> None:
    from omnimarket.nodes.node_ci_summary_registry_compute.handlers.handler_ci_summary_registry import (
        HandlerCiSummaryRegistry,
    )

    request = shipped_request()
    answer = HandlerCiSummaryRegistry().handle(request)
    path = write_resolved(tmp_path / "resolved.json", request)
    exclusions, check_modes, refusals = gate.load_resolved_registry(path)
    assert refusals == [] == answer.refusals
    assert check_modes == answer.check_modes
    assert {n: vars(e) for n, e in exclusions.items()} == {
        n: e.model_dump() for n, e in answer.exclusions.items()
    }


def test_registry_from_node_refusal_fails_the_gate_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_overlay = {
        "default_owner": "operator",
        "Tessl Reviewer": {"mode": "no-such-mode", "reason": "x"},
    }
    path = write_resolved(
        tmp_path / "resolved.json", shipped_request(check_modes_overlay=bad_overlay)
    )
    monkeypatch.setattr(gate, "REGISTRY_FILE", path)
    code, report = gate.evaluate_external_sweep([])
    assert code == EXIT_FAILURE, report
    assert "CI Summary registry check-modes: Tessl Reviewer" in report


DELEGATION_HEALTH_CONTEXT = "delegation-health-check / Delegation Health Check"


class TestDelegationHealthCheckLeavesRequiredListsOmn25514:
    """OMN-25514 (plan step S1-A): no PR or queue head waits on the signal."""

    @staticmethod
    def _main(
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        rows: list[dict[str, object]],
        event: str,
    ) -> tuple[int, str]:
        # After the exclusion expired (2026-12-17) and its entry was deleted.
        observation = datetime(2026, 12, 18, 12, tzinfo=UTC)

        class FixedClock(datetime):
            @classmethod
            def now(cls, tz: object = None) -> datetime:
                assert tz is UTC
                return observation

        monkeypatch.setattr(gate, "datetime", FixedClock)
        jobs = _healthy_jobs()
        if event == "merge_group":
            # OMN-19998: a merge_group run carries the full 20-split suite.
            jobs = [
                *(j for j in jobs if not str(j["name"]).startswith("Tests (Split ")),
                *(
                    _job(f"Tests (Split {i}/18)", conclusion="success")
                    for i in range(1, 19)
                ),
            ]
        (tmp_path / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
        (tmp_path / "check_runs.json").write_text(
            json.dumps({"check_runs": rows}), encoding="utf-8"
        )
        (tmp_path / "workflow_runs.json").write_text("[]", encoding="utf-8")
        code = gate.main(
            [
                "--jobs-file",
                str(tmp_path / "jobs.json"),
                "--check-runs-file",
                str(tmp_path / "check_runs.json"),
                "--head-workflow-runs-file",
                str(tmp_path / "workflow_runs.json"),
                "--event",
                event,
            ]
        )
        return code, ""

    @staticmethod
    def _required_rows() -> list[dict[str, object]]:
        return [
            _check_run(name)
            for name in EXPECTED_EXTERNAL_CONTEXTS
            if name != DELEGATION_HEALTH_CONTEXT
        ]

    def test_the_context_has_no_list_entry_and_no_exclusion(self) -> None:
        # The dated exclusion expired 2026-12-17 and is deleted; the context is in
        # no required list either.
        assert DELEGATION_HEALTH_CONTEXT not in EXPECTED_EXTERNAL_CONTEXTS
        assert DELEGATION_HEALTH_CONTEXT not in gate.EXTERNAL_CONTEXT_PRODUCERS
        shipped = gate.load_resolved_registry(gate.REGISTRY_FILE)[0]
        assert DELEGATION_HEALTH_CONTEXT not in shipped

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_a_head_without_the_row_reads_green(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        event: str,
    ) -> None:
        code, _ = self._main(tmp_path, monkeypatch, self._required_rows(), event)
        report = capsys.readouterr().out
        assert code == EXIT_SUCCESS, report
        assert DELEGATION_HEALTH_CONTEXT not in report

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_outside_service_red_row_reads_green_and_names_owner(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        event: str,
    ) -> None:
        # OMN-27674 (plan step S1b): the shipped overlay declares the context
        # outside_service, so its red passes and is printed with service and owner.
        rows = [
            *self._required_rows(),
            _check_run(DELEGATION_HEALTH_CONTEXT, conclusion="failure"),
        ]
        code, _ = self._main(tmp_path, monkeypatch, rows, event)
        report = capsys.readouterr().out
        assert code == EXIT_SUCCESS, report
        entry = read_shipped("ci_summary_external_check_modes.json")[
            DELEGATION_HEALTH_CONTEXT
        ]
        named = [
            line
            for line in report.splitlines()
            if DELEGATION_HEALTH_CONTEXT in line
            and f"outside service {entry['service']}, owner {entry['owner']}" in line
        ]
        assert named, report

    @pytest.mark.parametrize("event", ["pull_request", "merge_group"])
    def test_head_overlay_cannot_declare_its_own_outside_service(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        event: str,
    ) -> None:
        # Runs ci.yml's own restore line over a head whose overlay declares the
        # check it turns red, then resolves what the workflow would resolve.
        base = tmp_path / "tree"
        head = base / ".ci-summary-head" / "scripts" / "ci"
        head.mkdir(parents=True)
        (base / "scripts" / "ci").mkdir(parents=True)
        names = (
            "ci_summary_sweep_exclusions.json",
            "ci_summary_external_check_modes.contract.json",
            "ci_summary_external_check_modes.json",
        )
        for name in names:
            (base / "scripts" / "ci" / name).write_text(
                json.dumps(read_shipped(name)), encoding="utf-8"
            )
        overlay = read_shipped("ci_summary_external_check_modes.json")
        overlay["Unregistered Gate"] = {
            "mode": "outside_service",
            "owner": "self",
            "service": "self",
            "reason": "declared by the head",
        }
        (head / "ci_summary_external_check_modes.json").write_text(
            json.dumps(overlay), encoding="utf-8"
        )
        (restore,) = [
            step["run"]
            for step in yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]["ci-summary"][
                "steps"
            ]
            if step.get("name") == "Restore head gate script"
        ]
        for token in restore.split()[1:-1]:
            (base / token).write_text("", encoding="utf-8")
        subprocess.run(restore, shell=True, check=True, cwd=base)
        sweep, contract, modes = (
            json.loads((base / "scripts" / "ci" / n).read_text()) for n in names
        )
        resolved = write_resolved(
            tmp_path / "resolved.json",
            shipped_request(
                sweep_exclusions=sweep,
                check_modes_contract=contract,
                check_modes_overlay=modes,
            ),
        )
        # Positive control: the same entry in the BASE overlay is admitted.
        as_base = write_resolved(
            tmp_path / "as_base.json",
            shipped_request(check_modes_contract=contract, check_modes_overlay=overlay),
        )
        assert "failure" in gate.load_resolved_registry(as_base)[1]["Unregistered Gate"]
        monkeypatch.setattr(gate, "REGISTRY_FILE", resolved)
        assert "Unregistered Gate" not in gate.load_resolved_registry(resolved)[1]
        rows = [
            *self._required_rows(),
            _check_run("Unregistered Gate", conclusion="failure"),
        ]
        code, _ = self._main(tmp_path, monkeypatch, rows, event)
        report = capsys.readouterr().out
        assert "outside service self" not in report
        # Layer 5 judges pull_request heads only; a queue head is not swept.
        expected = EXIT_FAILURE if event == "pull_request" else EXIT_SUCCESS
        assert code == expected, report

    def test_control_an_undeclared_red_row_still_fails(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        rows = [
            *self._required_rows(),
            _check_run("Unregistered Gate", conclusion="failure"),
        ]
        code, _ = self._main(tmp_path, monkeypatch, rows, "pull_request")
        report = capsys.readouterr().out
        assert code == EXIT_FAILURE, report
        assert "Unregistered Gate" in report


class TestSupersessionWindowWaitsOnOwnJobsOmn16084:
    """OMN-16084: a wall-clock window must not end the wait while own jobs run.

    Measured on omnimarket#6749 (run started 2026-11-24T19:10Z): ``CI Summary``
    exited FAILURE at 19:32:44Z, 22 minutes in, while ``lint`` and eight
    ``Tests (Split n/20)`` rows were still in progress. The cause was not the
    poll deadline (90 minutes) but a ``skipped`` external row whose
    EXTERNAL_FAILURE_SUPERSESSION_GRACE_S (1200 s) window, counted from the
    row's own completion, had closed. FAILURE beats PENDING, so a slow runner
    start turned a replaceable row into a red verdict.
    """

    OBSERVED = datetime(2026, 11, 24, 19, 32, 44, tzinfo=UTC)

    @classmethod
    def _stale_row(cls, conclusion: str = "skipped") -> dict[str, object]:
        completed = cls.OBSERVED - timedelta(
            seconds=gate.EXTERNAL_FAILURE_SUPERSESSION_GRACE_S + 60
        )
        return {
            **_check_run("Unregistered Gate", conclusion=conclusion),
            "completed_at": completed.isoformat().replace("+00:00", "Z"),
        }

    def _main(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        jobs: list[dict[str, object]],
        rows: list[dict[str, object]],
    ) -> int:
        observed = self.OBSERVED

        class FixedClock(datetime):
            @classmethod
            def now(cls, tz: object = None) -> datetime:
                assert tz is UTC
                return observed

        monkeypatch.setattr(gate, "datetime", FixedClock)
        (tmp_path / "jobs.json").write_text(json.dumps(jobs), encoding="utf-8")
        (tmp_path / "check_runs.json").write_text(json.dumps(rows), encoding="utf-8")
        return gate.main(
            [
                "--jobs-file",
                str(tmp_path / "jobs.json"),
                "--check-runs-file",
                str(tmp_path / "check_runs.json"),
                "--event",
                "pull_request",
            ]
        )

    def _running(self) -> list[dict[str, object]]:
        jobs = _healthy_jobs()
        jobs.append(_job("Tests (Split 13/20)", status="in_progress", conclusion=None))
        return jobs

    @pytest.mark.parametrize("conclusion", ["skipped", "failure", "cancelled"])
    def test_expired_window_stays_pending_while_own_jobs_run(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        conclusion: str,
    ) -> None:
        rows = [*_healthy_check_runs(), self._stale_row(conclusion)]
        code = self._main(tmp_path, monkeypatch, self._running(), rows)
        assert code == EXIT_PENDING

    @pytest.mark.parametrize("conclusion", ["skipped", "failure", "cancelled"])
    def test_expired_window_fails_once_own_jobs_have_settled(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        conclusion: str,
    ) -> None:
        rows = [*_healthy_check_runs(), self._stale_row(conclusion)]
        code = self._main(tmp_path, monkeypatch, _healthy_jobs(), rows)
        assert code == EXIT_FAILURE

    def test_own_job_finished_red_fails_at_once_despite_running_jobs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        jobs = [*self._running(), _job("Runtime Sweep", conclusion="failure")]
        rows = [*_healthy_check_runs(), self._stale_row()]
        assert self._main(tmp_path, monkeypatch, jobs, rows) == EXIT_FAILURE

    def test_a_running_job_does_not_hold_a_conclusion_with_no_replacement_class(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """timed_out is never replaced by a re-run, so no hold applies to it."""
        rows = [*_healthy_check_runs(), self._stale_row("timed_out")]
        assert self._main(tmp_path, monkeypatch, self._running(), rows) == EXIT_FAILURE

    def test_a_missing_gate_job_stays_pending_for_the_poller_cap(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A job that never starts is PENDING; the poller's cap converts it."""
        jobs = [j for j in _healthy_jobs() if j["name"] != "Runtime Sweep"]
        rows = _healthy_check_runs()
        assert self._main(tmp_path, monkeypatch, jobs, rows) == EXIT_PENDING

    def test_a_future_completion_time_is_not_held(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The hold lifts the upper bound only; a skewed clock still fails."""
        row = self._stale_row()
        row["completed_at"] = "2026-11-25T19:32:44Z"
        rows = [*_healthy_check_runs(), row]
        assert self._main(tmp_path, monkeypatch, self._running(), rows) == EXIT_FAILURE

    def test_the_hold_is_off_unless_the_caller_proves_own_jobs_pending(self) -> None:
        """Called directly with no hold, the window is the strict clock reading."""
        state = gate.CheckRunState(
            name="x",
            status="completed",
            conclusion="skipped",
            started_at="",
            id=1,
            completed_at=str(self._stale_row()["completed_at"]),
            workflow_run_id=None,
        )
        assert gate.verdict_is_provisional(state, self.OBSERVED) is False


# OMN-27895: CI Summary never counts its own run as the replacement in flight.
#
# Recorded case: omnimarket#8199. CI Summary job 155200975307 polled to its
# 90-minute deadline while its printed summary said SUCCESS: a cancelled earlier
# CI run left two rows named by their unexpanded matrix templates, and the gate's
# own newer run counted as their replacement in flight. The fixture keeps the
# recorded names, times, event, job id and verdict shape; run ids, workflow id
# and the other job ids are stand-ins (the original payloads were not retained).

MKT8199_FIXTURE = (
    Path(__file__).resolve().parent
    / "fixtures/omn27895_own_run/mkt8199_cancelled_placeholders.json"
)
MKT8199_TESTS_TEMPLATE = (
    "Tests (Split ${{ matrix.split }}/${{ needs.detect-changes.outputs.split_count }})"
)
MKT8199_TUI_TEMPLATE = (
    "TUI Pilot (OMN-27617) (Split ${{ matrix.group }}/${{ strategy.job-total }})"
)


def _mkt8199_case() -> tuple[
    list[dict[str, object]], list[dict[str, object]], datetime, int
]:
    doc = json.loads(MKT8199_FIXTURE.read_text(encoding="utf-8"))
    now = datetime.fromisoformat(doc["at"].replace("Z", "+00:00"))
    return (
        copy.deepcopy(doc["check_runs"]),
        copy.deepcopy(doc["workflow_runs"]),
        now,
        int(doc["own_run_id"]),
    )


def _mkt8199_sweep(
    rows: list[dict[str, object]],
    runs: list[dict[str, object]],
    now: datetime,
    own: int,
    *,
    own_runs: bool = True,
) -> tuple[int, str]:
    return evaluate_external_sweep(
        rows,
        workflow_runs=runs,
        now=now,
        own_run_ids=frozenset({own}) if own_runs else frozenset(),
    )


def _mkt8199_state(
    run_id: int, completed_at: str = "2026-12-18T13:09:41Z"
) -> CheckRunState:
    return CheckRunState(
        name="Unregistered Gate",
        status="completed",
        conclusion="cancelled",
        started_at="2026-12-18T13:09:41Z",
        id=1,
        completed_at=completed_at,
        workflow_run_id=run_id,
    )


def test_own_run_recorded_case_replays_to_success_not_a_deadline_wait() -> None:
    """Before the fix this read PENDING on every poll until the deadline."""
    rows, runs, now, own = _mkt8199_case()
    code, report = _mkt8199_sweep(rows, runs, now, own)
    assert code == EXIT_SUCCESS, report
    assert "awaiting an automatic replacement" not in report
    assert "external sweep failures" not in report


def test_the_gates_own_run_is_never_the_replacement_in_flight() -> None:
    _rows, runs, _now, own = _mkt8199_case()
    old = next(r["id"] for r in runs if r["id"] != own)
    state = _mkt8199_state(int(str(old)))
    assert replacement_run_in_flight(state, runs)
    assert not replacement_run_in_flight(state, runs, own_run_ids=frozenset({own}))


def test_another_newer_run_still_holds_when_the_own_run_is_excluded() -> None:
    """A re-trigger that is not the gate's own run is still a replacement."""
    _rows, runs, _now, own = _mkt8199_case()
    old = int(str(next(r["id"] for r in runs if r["id"] != own)))
    other = {**next(r for r in runs if r["id"] == own), "id": own + 5}
    assert replacement_run_in_flight(
        _mkt8199_state(old), [*runs, other], own_run_ids=frozenset({own})
    )


def test_a_row_of_the_gates_own_run_is_not_held_by_its_own_new_attempt() -> None:
    _rows, runs, _now, own = _mkt8199_case()
    own_run = next(r for r in runs if r["id"] == own)
    own_run["run_started_at"] = "2026-12-18T14:30:00Z"
    state = _mkt8199_state(own, completed_at="2026-12-18T14:25:00Z")
    assert replacement_run_in_flight(state, runs)
    assert not replacement_run_in_flight(state, runs, own_run_ids=frozenset({own}))


class TestUnexpandedMatrixTemplateRowOmn27895:
    """The own run alone no longer holds a row: the template rows need their own rule."""

    def test_unexpanded_template_replaced_once_the_expanded_jobs_passed(self) -> None:
        rows, runs, now, own = _mkt8199_case()
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_SUCCESS, report
        assert MKT8199_TESTS_TEMPLATE in report
        assert MKT8199_TUI_TEMPLATE in report
        assert "replaced by expanded jobs" in report

    def test_unexpanded_template_still_held_while_an_expanded_job_runs(self) -> None:
        rows, runs, now, own = _mkt8199_case()
        running = next(r for r in rows if r["name"] == "Tests (Split 2/4)")
        running.update(status="in_progress", conclusion=None, completed_at=None)
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_PENDING, report
        assert "external sweep failures" not in report

    def test_unexpanded_template_fails_when_an_expanded_job_failed(self) -> None:
        rows, runs, now, own = _mkt8199_case()
        bad = next(r for r in rows if r["name"] == "Tests (Split 3/4)")
        bad["conclusion"] = "failure"
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert MKT8199_TESTS_TEMPLATE in report
        assert "cancelled_without_replacement" in report

    def test_unexpanded_template_fails_when_no_expanded_job_exists(self) -> None:
        rows, runs, now, own = _mkt8199_case()
        rows = [
            r
            for r in rows
            if not str(r["name"]).startswith("Tests (Split ")
            or r["name"] == MKT8199_TESTS_TEMPLATE
        ]
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert MKT8199_TESTS_TEMPLATE in report
        assert "cancelled_without_replacement" in report

    def test_unexpanded_template_fails_when_the_expanded_jobs_belong_to_another_workflow(
        self,
    ) -> None:
        rows, runs, now, own = _mkt8199_case()
        other_run = {**next(r for r in runs if r["id"] == own), "workflow_id": 7}
        other_run.update(status="completed")
        runs = [r for r in runs if r["id"] != own] + [other_run]
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert "cancelled_without_replacement" in report

    def test_unexpanded_template_fails_closed_without_the_head_workflow_run_index(
        self,
    ) -> None:
        rows, _runs, now, own = _mkt8199_case()
        code, report = evaluate_external_sweep(
            rows, workflow_runs=None, now=now, own_run_ids=frozenset({own})
        )
        assert code == EXIT_FAILURE, report

    def test_unexpanded_template_row_that_is_not_cancelled_is_not_replaced(
        self,
    ) -> None:
        rows, runs, now, own = _mkt8199_case()
        template = next(r for r in rows if r["name"] == MKT8199_TESTS_TEMPLATE)
        template["conclusion"] = "failure"
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert f"{MKT8199_TESTS_TEMPLATE} (failure)" in report


class TestARealCancelledJobWithNoReplacementStillFailsOmn27895:
    def test_a_named_cancelled_job_fails_with_only_the_own_run_newer(self) -> None:
        rows, runs, now, own = _mkt8199_case()
        old = int(str(next(r["id"] for r in runs if r["id"] != own)))
        rows.append(
            {
                "id": 155100000099,
                "name": "Unregistered Gate",
                "status": "completed",
                "conclusion": "cancelled",
                "started_at": "2026-12-18T13:09:41Z",
                "completed_at": "2026-12-18T13:09:41Z",
                "html_url": f"https://github.com/OmniNode-ai/omnimarket/actions/runs/{old}/job/1",
            }
        )
        code, report = _mkt8199_sweep(rows, runs, now, own)
        assert code == EXIT_FAILURE, report
        assert "Unregistered Gate (cancelled_without_replacement" in report

    def test_the_same_job_was_held_before_the_fix_by_the_own_run(self) -> None:
        rows, runs, now, own = _mkt8199_case()
        old = int(str(next(r["id"] for r in runs if r["id"] != own)))
        rows.append(
            {
                "id": 155100000099,
                "name": "Unregistered Gate",
                "status": "completed",
                "conclusion": "cancelled",
                "started_at": "2026-12-18T13:09:41Z",
                "completed_at": "2026-12-18T13:09:41Z",
                "html_url": f"https://github.com/OmniNode-ai/omnimarket/actions/runs/{old}/job/1",
            }
        )
        # Without the own-run exclusion the poller's own run reads as the replacement.
        code, _report = _mkt8199_sweep(rows, runs, now, own, own_runs=False)
        assert code == EXIT_PENDING


class TestWiredIntoTheProductionPollerOmn27895:
    """``main`` passes ``--current-run-id`` through to the replacement check."""

    @staticmethod
    def _run_main(tmp_path: Path, own_flag: bool, *, real_cancelled: bool) -> int:
        rows, runs, _now, own = _mkt8199_case()
        old = int(str(next(r["id"] for r in runs if r["id"] != own)))
        if real_cancelled:
            rows.append(
                {
                    "id": 155100000099,
                    "name": "Unregistered Gate",
                    "status": "completed",
                    "conclusion": "cancelled",
                    "started_at": "2026-12-18T13:09:41Z",
                    "completed_at": "2026-12-18T13:09:41Z",
                    "html_url": f"https://github.com/OmniNode-ai/omnimarket/actions/runs/{old}/job/1",
                }
            )
        # ``main`` reads the wall clock, which is hours past the recorded 13:09Z.
        jobs: list[dict[str, object]] = [
            {
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
            for name in (*gate.STRICT_GATE_JOBS, *gate.SKIPPABLE_GATE_JOBS)
        ]
        jobs.append(
            {
                "name": "Tests (Split 1/4)",
                "status": "completed",
                "conclusion": "success",
                "run_attempt": 1,
            }
        )
        jobs.append(
            {
                "name": gate.SELF_JOB_NAME,
                "status": "in_progress",
                "conclusion": None,
                "run_attempt": 1,
            }
        )
        external = [
            {
                "name": name,
                "status": "completed",
                "conclusion": "success",
                "started_at": "2026-12-18T14:00:00Z",
            }
            for name in gate.EXPECTED_EXTERNAL_CONTEXTS
        ]
        files: dict[str, object] = {
            "jobs.json": jobs,
            "check_runs.json": {"check_runs": [*external, *rows]},
            "head.json": runs,
        }
        for name, payload in files.items():
            (tmp_path / name).write_text(json.dumps(payload), encoding="utf-8")
        args = [
            "--jobs-file",
            str(tmp_path / "jobs.json"),
            "--check-runs-file",
            str(tmp_path / "check_runs.json"),
            "--head-workflow-runs-file",
            str(tmp_path / "head.json"),
            "--event",
            "pull_request",
        ]
        if own_flag:
            args += ["--current-run-id", str(own)]
        return gate.main(args)

    def test_own_run_recorded_case_passes_with_the_current_run_id(
        self, tmp_path: Path
    ) -> None:
        assert (
            self._run_main(tmp_path, own_flag=True, real_cancelled=False)
            == EXIT_SUCCESS
        )

    def test_own_run_does_not_clear_a_real_cancelled_job(self, tmp_path: Path) -> None:
        assert (
            self._run_main(tmp_path, own_flag=True, real_cancelled=True) == EXIT_FAILURE
        )

    def test_a_real_cancelled_job_is_held_by_the_own_run_without_the_flag(
        self, tmp_path: Path
    ) -> None:
        """The flag is what stops the own run counting: this is the old behaviour."""
        assert (
            self._run_main(tmp_path, own_flag=False, real_cancelled=True)
            == EXIT_PENDING
        )
