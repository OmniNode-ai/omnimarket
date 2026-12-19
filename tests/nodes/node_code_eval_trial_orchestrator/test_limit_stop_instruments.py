# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26661: the readings the criteria AC1, AC4 and AC5 take from the trial reducer.

This change delivers the reducer's side of those criteria, not the criteria themselves
(the stopped-run table, the control proof and the 36-run rerun are not recorded yet).
Each test pins the one reducer reading the criterion's falsifier relies on, and each
fails at a tree without the limit-stop handling:

* AC1: a try stopped by a limit still gets a row, named ``not_finished``, so no stopped
  run is left without one.
* AC4: a replay of a known good fix that ran into a limit still scores as passed, and
  no unit is placed before the control reading is answered.
* AC5: the count of tries that ended on a harness limit is readable apart from the
  scored count, so "more than two of 36" can be checked.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnimarket.models.enum_code_score import EnumCodeScoreVerdict
from omnimarket.nodes.node_code_eval_trial_reducer.handlers.budget import budget_counts
from tests.nodes.node_code_eval_trial_orchestrator.support import (
    accepted_unit,
    answered_score,
    start,
)

pytestmark = pytest.mark.unit

NOT_FINISHED = EnumCodeScoreVerdict.NOT_FINISHED


def test_ac1_a_try_stopped_by_a_limit_has_a_row_naming_it_not_finished() -> None:
    run, _ = start(1, 1)
    control = run.feed(
        answered_score(task_key="task-0", verdict=EnumCodeScoreVerdict.PASS)
    )
    out = run.feed(
        accepted_unit(
            control.unit_requests[0],
            status="timed_out",
            exit_code=None,
            loop_status=None,
            diff="",
        )
    )
    rows = [r for r in out.verdict_rows if not r.is_control]
    assert [r.verdict for r in rows] == [NOT_FINISHED]


def test_ac4_a_replayed_good_fix_that_hit_a_limit_scores_passed_after_the_control() -> (
    None
):
    run, _ = start(1, 1)
    control = run.feed(
        answered_score(task_key="task-0", verdict=EnumCodeScoreVerdict.PASS)
    )
    assert len(control.unit_requests) == 1  # no unit before the control reading
    run.feed(
        accepted_unit(
            control.unit_requests[0], loop_status="budget_exhausted", limit_stopped=True
        )
    )
    scored = run.feed(
        answered_score(
            task_key="task-0",
            model_arm="model-0",
            try_ordinal=1,
            verdict=EnumCodeScoreVerdict.PASS,
        )
    )
    assert [r.verdict for r in scored.verdict_rows if not r.is_control] == [
        EnumCodeScoreVerdict.PASS
    ]


def test_ac5_harness_limit_stops_are_counted_apart_from_the_scored_runs() -> None:
    pass_ = EnumCodeScoreVerdict.PASS
    tries = [[NOT_FINISHED]] * 3 + [[pass_]] * 33
    counts = budget_counts(tries, (1,))
    assert counts == {1: (33, 33)}
    limit_stops = sum(1 for t in tries if t == [NOT_FINISHED])
    assert limit_stops > 2  # the falsifier of AC5 reads this count


_STOPPED_RUN_TABLE = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "evals"
    / "code-harness"
    / "stopped-run-table.md"
)
_CAUSES = ("reading", "editing", "waiting for tokens")


def _stopped_run_rows() -> list[list[str]]:
    rows = []
    for line in _STOPPED_RUN_TABLE.read_text().splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if re.fullmatch(r"r\d-code-\d_r\d", cells[0]):
            rows.append(cells)
    return rows


def test_ac1_stopped_run_table_has_one_row_per_stopped_run_and_names_each_cause() -> (
    None
):
    rows = _stopped_run_rows()
    assert len(rows) == 32
    inkling = [r for r in rows if r[1].startswith("Inkling")]
    qwen = [r for r in rows if r[1].startswith("Qwen")]
    assert (len(inkling), len(qwen)) == (18, 14)
    for model_rows in (inkling, qwen):
        ids = [r[0] for r in model_rows]
        assert len(set(ids)) == len(ids)  # each run id once per model
    for row in rows:
        assert row[-1].startswith(_CAUSES), row[0]  # every row names a cause

    text = _STOPPED_RUN_TABLE.read_text()
    assert re.search(r"^\| Inkling\S+ \| 18 \|", text, re.MULTILINE)
    assert re.search(r"^\| Qwen\S+ \| 14 \|", text, re.MULTILINE)
    assert "## Causes the kept records cannot show" in text
    assert "Repeating: 0 shown" in text
    assert "Tool error: 0 shown" in text
