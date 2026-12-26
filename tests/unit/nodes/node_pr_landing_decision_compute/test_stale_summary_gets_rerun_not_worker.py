# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A head red only on a stale aggregate gets one rerun and no fix worker (OMN-20497 AC8).

The aggregate (CI Summary) is stale when an input was cancelled or skipped, or passed after the aggregate
completed. ``classify_stale_summary`` decides; the landing decision only acts on its answer. A real red beside
the aggregate, and an aggregate that completed after every input, keep the fix worker (the controls).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_classify_stale_summary import (
    HandlerClassifyStaleSummary,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_stale_summary_facts import (
    ModelStaleSummaryFacts,
)

pytestmark = pytest.mark.unit

KEY = "OmniNode-ai/omnimarket#9202"
HEAD = "c" * 40
START = datetime(2026, 12, 26, 15, 0, tzinfo=UTC)
EARLY = "2026-12-26T14:00:00Z"
SUMMARY_AT = "2026-12-26T14:10:00Z"
LATE = "2026-12-26T14:20:00Z"

SUMMARY = ["CI Summary", "completed", "failure", SUMMARY_AT]
PASSED_SINCE = [["Lint", "completed", "success", LATE]]
CANCELLED = [["Lint", "completed", "cancelled", EARLY]]


def _kind(rows: list[list[str]], red: tuple[str, ...]) -> str | None:
    """What the operation answers for these watcher rows."""
    ci = {"sha": HEAD, "red": list(red), "runs": [SUMMARY, *rows]}
    facts = ModelStaleSummaryFacts.model_validate({"ci": ci, "head": HEAD})
    kind = HandlerClassifyStaleSummary().handle(facts).kind
    return None if kind is None else kind.value


def _facts(
    rows: list[list[str]],
    *,
    red: tuple[str, ...] = ("CI Summary",),
    state: dict[str, Any] | None = None,
    after: timedelta = timedelta(),
    **fields: Any,
) -> ModelLandingFacts:
    return ModelLandingFacts.model_validate(
        {
            "tick": 100 if state is None else 101,
            "observed_at": (START + after).isoformat(),
            "prs": [
                {
                    "pr": KEY,
                    "head_sha": HEAD,
                    "state": "open",
                    "ci": "red",
                    "red_class": "product",
                    "red_checks": list(red),
                    "stale_summary_kind": _kind(rows, red),
                    "merge_state": "blocked",
                    "created_at": "2026-12-26T13:00:00Z",
                    **fields,
                }
            ],
            "state": state or {"last_tick": 99},
        }
    )


def _actions(decision: ModelLandingDecision) -> list[str]:
    return [a.kind.value for a in decision.actions]


@pytest.mark.parametrize("rows", [PASSED_SINCE, CANCELLED], ids=["passed", "cancelled"])
def test_one_rerun_then_no_worker_on_the_same_head(rows: list[list[str]]) -> None:
    first = decide_landing(_facts(rows))
    assert _actions(first) == ["rerun"]

    again = decide_landing(_facts(rows, state=first.next_state.model_dump(mode="json")))
    assert _actions(again) == []


def test_a_stale_red_the_rerun_never_cleared_gets_a_worker_past_the_bound() -> None:
    first = decide_landing(_facts(CANCELLED))

    later = decide_landing(
        _facts(
            CANCELLED,
            state=first.next_state.model_dump(mode="json"),
            after=timedelta(days=2),
        )
    )

    assert _actions(later) == ["dispatch_worker"]


@pytest.mark.parametrize(
    ("rows", "red"),
    [
        ([["Lint", "completed", "success", EARLY]], ("CI Summary",)),
        ([["Lint", "completed", "failure", LATE]], ("CI Summary", "Lint")),
        ([*CANCELLED, ["Tests", "completed", "failure", EARLY]], ("CI Summary",)),
        ([*CANCELLED, ["Tests", "in_progress", "", ""]], ("CI Summary",)),
        ([], ("CI Summary",)),
    ],
    ids=["summary-saw-the-pass", "real-red", "unlisted-failure", "running", "no-rows"],
)
def test_control_a_red_that_is_not_stale_keeps_the_worker(
    rows: list[list[str]], red: tuple[str, ...]
) -> None:
    assert _actions(decide_landing(_facts(rows, red=red))) == ["dispatch_worker"]


def test_control_a_conflicting_head_keeps_the_worker() -> None:
    facts = _facts(CANCELLED, merge_state="conflicting")

    assert _actions(decide_landing(facts)) == ["dispatch_worker"]
