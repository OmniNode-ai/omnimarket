# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A declared writer login is judged by the goal-scope rule like a person (OMN-28008).

The watcher facts node reads which logins the settings store declares as writers and applies the
one goal-scope admission rule to their pull requests exactly as to a person's. A login the
setting does not declare gets no writer treatment: a bot's pull request under it is never admitted.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import NoReturn
from uuid import UUID

import pytest

from omnimarket.models.goal_scope_admission import (
    ModelGoalCandidate,
    ModelGoalScopeAdmissionRequest,
    ModelGoalScopeAdmissionResult,
    ModelGoalTicketRule,
    ModelTicketFacts,
)
from omnimarket.nodes.node_goal_scope_admission_compute.handlers.handler_goal_scope_admission import (
    HandlerGoalScopeAdmission,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    load_head_lab_line_rule,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.goal_admission_source import (
    LiveGoalAdmissionSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    HandlerPrLandingWatcherFacts,
    InMemoryLandingFactsSink,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_ports import (
    InMemoryWatcherStateSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    EnumWatcherFactsFailureReason,
    ModelWatcherFactsRequest,
    ModelWatcherFactsResult,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 10, 9, 0, 0, tzinfo=UTC)
STAMP = (NOW - timedelta(seconds=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
RUN = UUID("00000000-0000-4000-8000-000000000008")
WRITER = "example-writer"
BASE_TIP = "b" * 40
RULE = ModelGoalTicketRule(
    roots=frozenset({"OMN-1"}),
    endpoint="https://linear.invalid/graphql",
    cache_seconds=60,
    reads_per_tick=10,
    read_timeout_seconds=5,
    max_depth=3,
)


class _Goal:
    def __init__(self, logins: frozenset[str]) -> None:
        self.logins = logins

    def declared_write_logins(self) -> frozenset[str]:
        return self.logins

    def admit(
        self, request: ModelGoalScopeAdmissionRequest
    ) -> ModelGoalScopeAdmissionResult:
        return HandlerGoalScopeAdmission().handle(request)

    def admission_request(
        self, candidates: dict[str, ModelGoalCandidate]
    ) -> ModelGoalScopeAdmissionRequest:
        return ModelGoalScopeAdmissionRequest(
            candidates=candidates,
            rule=RULE,
            ticket_facts={
                "OMN-2": ModelTicketFacts(parent="OMN-1"),
                "OMN-3": ModelTicketFacts(parent=None),
            },
        )


def _entry(number: int, author: str, ticket: str, *, bot: bool) -> dict[str, object]:
    return {
        "facts": {
            "repo": "omnimemory",
            "number": number,
            "state": "OPEN",
            "draft": False,
            "head_sha": str(number) * 40,
            "base": "dev",
            "author": author,
            "author_is_bot": bot,
            "title": f"feat({ticket}): change",
            "body": "",
            "created_at": "2026-11-09T22:25:22Z",
        },
    }


def _run(logins: frozenset[str]) -> tuple[ModelWatcherFactsResult, set[str]]:
    writer_app = f"app/{WRITER}"
    state = {
        "last_tick": STAMP,
        "branches": {"omnimemory@dev": {"sha": BASE_TIP}},
        "prs": {
            "omnimemory#1": _entry(1, "person", "OMN-2", bot=False),
            "omnimemory#2": _entry(2, "person", "OMN-3", bot=False),
            "omnimemory#3": _entry(3, writer_app, "OMN-2", bot=True),
            "omnimemory#4": _entry(4, writer_app, "OMN-3", bot=True),
            "omnimemory#5": _entry(5, "undeclared-bot[bot]", "OMN-2", bot=True),
            "omnimemory#6": _entry(6, "", "OMN-2", bot=True),
        },
    }
    sink = InMemoryLandingFactsSink()
    result = HandlerPrLandingWatcherFacts(
        state_source=InMemoryWatcherStateSource(state),
        sink=sink,
        now=lambda: NOW,
        goal_admission=_Goal(logins),
        lab_rule=load_head_lab_line_rule(),
    ).handle(ModelWatcherFactsRequest(correlation_id=RUN))
    return result, {p.pr.rpartition("#")[2] for p in sink.written[0].prs}


def test_writer_goal_rule_admits_and_keeps_out_like_a_person() -> None:
    # A blank name in the declaration makes no writer of a bot that carries no login.
    result, written = _run(frozenset({f"{WRITER}[bot]", " "}))
    assert written == {"1", "3"}
    assert result.written is not None
    held = result.written.goal_held
    assert "under no goal root" in held["OmniNode-ai/omnimemory#2"]
    assert "under no goal root" in held["OmniNode-ai/omnimemory#4"]


def test_writer_goal_rule_gives_an_undeclared_login_no_writer_treatment() -> None:
    result, written = _run(frozenset())
    assert written == {"1"}
    assert result.written is not None
    assert (
        "not a declared write login"
        in (result.written.goal_held["OmniNode-ai/omnimemory#3"])
    )
    assert "OmniNode-ai/omnimemory#5" in result.written.goal_held


def _broken() -> NoReturn:
    raise ValueError("carries unknown keys")


def _live(*, rule: ModelGoalTicketRule | None) -> LiveGoalAdmissionSource:
    return LiveGoalAdmissionSource(
        admission=HandlerGoalScopeAdmission().handle,
        post=lambda _query, _variables: {"issues": {"nodes": []}},
        rule=lambda: rule,
        scope=_broken,
        write_logins=frozenset,
    )


def test_writer_goal_rule_an_unusable_scope_leaves_the_rule_deciding() -> None:
    request = _live(rule=RULE).admission_request({})
    assert isinstance(request, ModelGoalScopeAdmissionRequest)
    assert (request.rule, request.scope) == (RULE, None)


def test_writer_goal_rule_nothing_readable_writes_no_facts() -> None:
    sink = InMemoryLandingFactsSink()
    result = HandlerPrLandingWatcherFacts(
        state_source=InMemoryWatcherStateSource({"last_tick": STAMP, "prs": {}}),
        sink=sink,
        now=lambda: NOW,
        goal_admission=_live(rule=None),
        lab_rule=load_head_lab_line_rule(),
    ).handle(ModelWatcherFactsRequest(correlation_id=RUN))
    assert result.failure_reason is EnumWatcherFactsFailureReason.GOAL_UNREADABLE
    assert sink.written == []
