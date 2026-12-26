# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Pure check-run rules used by the DoD evidence effect handler: which run is green,
which is the latest of one context, and which counts toward a PR's own rollup."""

from __future__ import annotations

# Raw Checks API ``conclusion`` values (lowercase) that are NOT a failure —
# OMN-15709's ``commits/{sha}/check-runs`` rollup carries ``status`` +
# ``conclusion`` separately rather than ``gh pr checks``' single normalized
# ``state`` string; a run only counts as green when ``status == "completed"``
# AND its conclusion is one of these.
_GH_CHECK_RUN_GREEN_CONCLUSIONS = frozenset({"success", "skipped", "neutral"})


def _is_green_check_run(run: dict[str, object]) -> bool:
    """A raw Checks-API check-run is green iff it completed with a
    non-failing conclusion — the two-field (``status``/``conclusion``)
    equivalent of ``gh pr checks``' single normalized ``state`` string."""
    status = str(run.get("status") or "").lower()
    conclusion = str(run.get("conclusion") or "").lower()
    return status == "completed" and conclusion in _GH_CHECK_RUN_GREEN_CONCLUSIONS


def _latest_check_run_key(run: dict[str, object]) -> tuple[int, str, int]:
    """Sort key implementing OMN-15852's latest-completed-run-wins ordering
    for check-runs sharing a single ``(name, sha)`` pair — a rerun creates a
    NEW check-run object rather than replacing the old one, so the raw
    Checks API can carry multiple entries for one required context name on
    one commit.

    Tier 0 (completed): ordered by the run's own ``completed_at``. GitHub's
    check-run timestamps are fixed-width ISO-8601 UTC (``...Z``), so plain
    string comparison is chronologically correct — no datetime parsing, no
    parse-failure branch to fail open through.

    Tier 1 (not completed — queued/in_progress/etc.): sorts AFTER every
    completed run. A rerun only starts once the prior attempt has finished,
    so an in-progress run is chronologically the most recent attempt for
    this context — it must not be shadowed by an earlier COMPLETED run
    (semantics guard: never credit in-progress).

    Within either tier, ties (identical ``completed_at``, or multiple
    simultaneously-pending runs) are broken by the greatest ``id`` —
    GitHub assigns check-run ids in monotonically increasing creation
    order, which settles the OMN-15446 same-second case independent of
    fetch/list ordering.
    """
    status = str(run.get("status") or "").lower()
    completed_at = run.get("completed_at")
    completed_at_str = completed_at if isinstance(completed_at, str) else ""
    run_id = run.get("id")
    run_id_int = run_id if isinstance(run_id, int) else -1
    tier = 0 if status == "completed" else 1
    return (tier, completed_at_str, run_id_int)


def _latest_check_run(
    runs: list[dict[str, object]],
) -> dict[str, object] | None:
    """Collapse ``runs`` (already filtered to a single required-context name
    on a single commit sha) to the one run that authoritatively represents
    that context's CURRENT state, per :func:`_latest_check_run_key`. Returns
    ``None`` for an empty input, matching the "context produced zero runs
    here" case callers already handle."""
    if not runs:
        return None
    return max(runs, key=_latest_check_run_key)


def _check_run_is_own_or_ambiguous(
    run: dict[str, object],
    pr_head_branch: str,
    suite_branch: dict[int, str | None],
) -> bool:
    """Whether ``run`` counts toward the PR's OWN evidence rollup.

    OMN-15709 (ruling R-b): ``check_suite.pull_requests[]`` is empty on real
    GitHub responses (43/43 in the OCC #5745/#5749 trace) and cannot
    discriminate, so branch attribution is done via the check-run's
    ``check_suite.id`` resolved against a ``commits/{sha}/check-suites``
    listing's ``head_branch``. A run is:

    * OWN — its suite resolves to a branch and that branch IS the PR's own
      ``headRefName``. Included.
    * AMBIGUOUS — its suite is missing from the listing, has no ``id``, or
      the listing carries a null/empty ``head_branch`` for it. Attribution
      cannot be proven either way, so this fails closed and is included
      (never silently excluded — AC2).
    * PROVABLY FOREIGN — its suite resolves to a DIFFERENT, known branch.
      Excluded: a different branch's PASS or FAIL must not influence this
      PR's own evidence.
    """
    suite = run.get("check_suite")
    suite_id = suite.get("id") if isinstance(suite, dict) else None
    if isinstance(suite_id, int) and suite_id in suite_branch:
        branch = suite_branch[suite_id]
        if branch is not None:
            return branch == pr_head_branch
    return True  # ambiguous: unresolved suite id or null head_branch
