# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live sources fill the by-PR facts from the PR watcher state, and a merged PR alone meets no criterion."""

from __future__ import annotations

from typing import Any, cast

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LinearIssue,
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    ModelSprintCloserPlan,
)

pytestmark = pytest.mark.unit

STATE: dict[str, object] = {
    "prs": {
        "a": {
            "facts": {
                "state": "MERGED",
                "repo": "OmniNode-ai/omnimarket",
                "number": 10,
                "title": "OMN-1: fix",
                "head_ref": "omn-1-fix",
            }
        },
        "b": {
            "facts": {
                "state": "MERGED",
                "repo": "OmniNode-ai/omnimarket",
                "number": 12,
                "title": "OMN-3: fix",
                "head_ref": "omn-3-fix",
            }
        },
        "c": {
            "facts": {
                "state": "OPEN",
                "repo": "OmniNode-ai/omnimarket",
                "number": 13,
                "title": "OMN-3: more",
                "head_ref": "omn-3-more",
            }
        },
    }
}


class _Linear:
    def __init__(self) -> None:
        self.done: list[str] = []

    def read_issue(self, ticket_id: str) -> LinearIssue:
        return LinearIssue(
            identifier=ticket_id,
            title=ticket_id,
            description="- [ ] AC1: one\n",
            state="In Review",
            assignee="Owner",
            child_count=0,
        )

    def comment(self, ticket_id: str, body: str) -> None:
        pass

    def set_done(self, ticket_id: str) -> None:
        self.done.append(ticket_id)


class _NoContract:
    def run(self, ticket_id: str) -> tuple[None, str, tuple[()]]:
        return None, "no contract", ()


def _run(state: dict[str, object] | None, ticket: str) -> tuple[Any, _Linear]:
    linear = _Linear()
    sources = LiveSprintCloserSources(
        linear=cast(Any, linear),
        dod=cast(Any, _NoContract()),
        pr_state=lambda: state,
        overlay=load_scope_overlay(),
    )
    plan = ModelSprintCloserPlan(
        project_id="p", owner_assignees=("Owner",), actor="t (none)", dry_run=False
    )
    return sources.run_ticket(plan, ticket), linear


def test_merged_pr_in_watcher_state_alone_leaves_the_criterion_open() -> None:
    outcome, linear = _run(STATE, "OMN-1")
    assert outcome.action is EnumCloserAction.COMMENT_MISSING
    assert linear.done == []
    assert any("merged pull request alone" in m for m in outcome.missing)
    assert any("OmniNode-ai/omnimarket#10" in e for e in outcome.evidence)


def test_open_pr_keeps_the_ticket_open() -> None:
    outcome, linear = _run(STATE, "OMN-3")
    assert outcome.action is not EnumCloserAction.SET_DONE
    assert linear.done == []
    assert any("AC1 is open" in m for m in outcome.missing)


def test_unreadable_watcher_state_closes_nothing() -> None:
    outcome, linear = _run(None, "OMN-1")
    assert outcome.action is not EnumCloserAction.SET_DONE
    assert linear.done == []
