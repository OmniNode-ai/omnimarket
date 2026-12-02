# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A draft pull request's red job log is filled, behind every live run (OMN-19998).

Recorded failure: omnimarket#7206, a draft, ended eight lanes blocked because the filler skipped every draft, so its
job logs were never cached and every read answered JOB-LOG-CACHE-MISS with no GitHub call made.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_job_log_filler_effect.handlers.handler_job_log_filler import (
    select_merge_relevant_runs,
)
from tests.nodes.node_job_log_filler_effect.planted import (
    RED_JOB,
    _record,
    overlay,
)

pytestmark = pytest.mark.unit

DRAFT_JOB = 128000000101


def _state(**draft_changes: Any) -> dict[str, Any]:
    draft: dict[str, Any] = {
        "cls": "held-excluded",
        "red": ["Tests Gate"],
        "detail": [["Tests Gate", str(DRAFT_JOB), "2026-11-07T23:00:00Z"]],
        "draft": True,
    }
    draft.update(draft_changes)
    return {
        "prs": {
            "omnimarket#1": _record(
                1,
                "red",
                red=["Tests Gate"],
                detail=[["Tests Gate", str(RED_JOB), "2026-11-07T22:00:00Z"]],
            ),
            "omnimarket#2": _record(2, **draft),
        }
    }


def test_a_draft_at_its_ci_head_follows_the_live_run_inside_the_cap() -> None:
    runs, stale = select_merge_relevant_runs(_state(), overlay())
    assert [r.job_id for r in runs] == [RED_JOB, DRAFT_JOB]
    assert stale == 0
    # a cap of one job reads the live run; the draft is never ahead of it
    assert [r.job_id for r in runs[:1]] == [RED_JOB]


def test_a_draft_ranks_after_a_live_run_that_completed_earlier() -> None:
    state = _state()
    # the draft's job completed after the live one, yet stays behind it
    assert state["prs"]["omnimarket#2"]["ci"]["detail"][0][2] > "2026-11-07T22:00:00Z"
    runs, _ = select_merge_relevant_runs(state, overlay(always_job_names=()))
    assert runs[0].job_id == RED_JOB


def test_a_draft_with_a_stale_ci_row_is_excluded() -> None:
    runs, stale = select_merge_relevant_runs(_state(ci_sha="b" * 40), overlay())
    assert [r.job_id for r in runs] == [RED_JOB]
    assert stale == 1


def test_a_non_draft_hold_stays_excluded() -> None:
    runs, _ = select_merge_relevant_runs(_state(draft=False), overlay())
    assert [r.job_id for r in runs] == [RED_JOB]


def test_a_merged_draft_is_excluded() -> None:
    runs, _ = select_merge_relevant_runs(_state(state="MERGED"), overlay())
    assert [r.job_id for r in runs] == [RED_JOB]
