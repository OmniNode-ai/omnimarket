# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A draft-skipped reusable caller is not a red once its inner job ran (OMN-26815).

A job that calls a reusable workflow and is skipped by its ``if:`` writes one
check-run under the caller's own name. When the same job runs, it writes
``<caller> / <inner job>`` and nothing under the caller's name. omnimarket#9375
ran once as a draft and once ready on one head, so the skipped caller row was
never superseded and the default-deny sweep failed CI Summary on it.
"""

from __future__ import annotations

import pytest

from scripts.ci.ci_summary_gate import (
    EXIT_FAILURE,
    EXIT_SUCCESS,
    evaluate_external_sweep,
)

pytestmark = pytest.mark.unit

CALLER = "Runner Route (OMN-18031)"
INNER = f"{CALLER} / route"
HEAD = "a" * 40


def _row(
    name: str, conclusion: str, run_id: int, head_sha: str = HEAD
) -> dict[str, object]:
    return {
        "id": run_id,
        "name": name,
        "head_sha": head_sha,
        "status": "completed",
        "conclusion": conclusion,
        "started_at": "2026-12-27T20:40:35Z",
        "completed_at": "2026-12-27T20:42:00Z",
    }


def _sweep(
    *rows: dict[str, object], in_run_names: frozenset[str] = frozenset()
) -> tuple[int, str]:
    return evaluate_external_sweep(
        list(rows), expected=(), in_run_names=in_run_names, sweep_exclusions={}
    )


@pytest.mark.parametrize(
    "in_run_names",
    [frozenset(), frozenset({INNER})],
    ids=["inner-swept", "inner-asserted-by-an-earlier-layer"],
)
def test_a_skipped_caller_passes_when_its_inner_job_passed(
    in_run_names: frozenset[str],
) -> None:
    code, report = _sweep(
        _row(CALLER, "skipped", 1),
        _row(INNER, "success", 2),
        in_run_names=in_run_names,
    )

    assert code == EXIT_SUCCESS, report


def test_a_failed_inner_job_still_fails() -> None:
    code, report = _sweep(_row(CALLER, "skipped", 1), _row(INNER, "failure", 2))

    assert code == EXIT_FAILURE
    assert INNER in report


@pytest.mark.parametrize(
    "others",
    [
        (),
        (_row(INNER, "skipped", 2),),
        (_row(INNER, "success", 2, head_sha="b" * 40),),
        (_row(f"{CALLER} extra / route", "success", 2),),
    ],
    ids=["alone", "inner-skipped", "inner-on-another-head", "other-caller"],
)
def test_a_skipped_row_with_no_inner_verdict_on_this_head_still_fails(
    others: tuple[dict[str, object], ...],
) -> None:
    code, report = _sweep(_row(CALLER, "skipped", 1), *others)

    assert code == EXIT_FAILURE, report


def test_a_failed_caller_row_is_not_excused_by_its_inner_job() -> None:
    code, _report = _sweep(_row(CALLER, "failure", 1), _row(INNER, "success", 2))

    assert code == EXIT_FAILURE
