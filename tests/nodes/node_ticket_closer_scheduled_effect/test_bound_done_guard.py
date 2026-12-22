# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Neither source can bypass the last open-PR read or the independent Done read."""

from __future__ import annotations

from datetime import timedelta
from functools import partial
from pathlib import Path

import pytest

from omnimarket.handlers.runtime_proof_close_rules import GitRevisionContainment
from omnimarket.handlers.scm.handler_gateway_read_client import (
    DEFAULT_GATEWAY_TIMEOUT_S,
    GatewayReadError,
    HandlerGatewayReadClient,
)
from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelOpenPrFactsResult,
)
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_closer import EnumCloserAction, ModelCloserVerifyReading
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_dod_verify.services.criteria_drift import criteria_revision
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    bound_profile,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    handler_ticket_closer_scheduled as scheduled,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    GitCloneMergeReader,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.dod_verify_reading import (
    DodVerifyReader,
)
from tests.nodes.node_ticket_closer_scheduled_effect import (
    test_gateway_open_prs as gateway,
)
from tests.nodes.node_ticket_closer_scheduled_effect import (
    test_watcher_merged_candidate_source as watcher,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_golden_chain_ticket_closer import (
    tick,
)
from tests.nodes.node_ticket_closer_scheduled_effect.test_ticket_reader import (
    BODY,
    Call,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-23277"


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("clear", ""),
        ("reopened", "unconfirmed"),
        ("watcher_conflict", "open pull request"),
        ("opened_during_verify", "open pull request"),
        ("truncated", "truncated"),
        ("unavailable", "unread"),
        ("wrong_repo", "repository"),
        ("missing_prs", "incomplete"),
        ("short_page", "incomplete"),
        ("duplicate", "incomplete"),
        ("stale_watcher", "could not read"),
        ("no_verify_share", "budget"),
        ("out_of_time", "budget"),
        ("late_answer", "budget"),
        ("wrong_ticket_readback", "unconfirmed"),
    ],
)
async def test_bound_close_requires_current_pr_evidence_and_done_readback(
    case: str, reason: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope = gateway.scope()
    clone = tmp_path / "omnimarket"
    (clone / ".git").mkdir(parents=True)
    state = tmp_path / ".claude_scratch" / "pr-watcher" / "state.json"
    state.parent.mkdir(parents=True)
    monkeypatch.setattr(watcher, "load_scope_overlay", lambda: scope)
    watcher._state(state, watcher.MERGED)
    now = watcher.NOW
    if case == "stale_watcher":
        now += timedelta(seconds=scope.watcher_tick_max_age_seconds)
    monkeypatch.setattr(bound_profile, "load_scope_overlay", lambda: scope)
    monkeypatch.setattr(
        scheduled,
        "bound_closer_parts",
        partial(bound_profile.bound_closer_parts, clock=lambda: now),
    )
    monkeypatch.setattr(
        GitCloneMergeReader,
        "merge_many",
        lambda *_: {TICKET: (str(clone), gateway.SHA)},
    )
    monkeypatch.setattr(
        GitRevisionContainment,
        "contains",
        lambda _self, *, change_sha, revision: change_sha == revision == gateway.SHA,
    )
    monkeypatch.setattr(bound_profile, "build_runtime_receipts", lambda _: None)
    events: list[str] = []
    call = Call()
    elapsed = 0.0
    schedule = gateway.contract_schedule()
    timeout = schedule.ticket_timeout_seconds
    assert timeout is not None
    # With one gateway wait and three ticket calls reserved, no time is left
    # for verification at this boundary.
    budget = (
        DEFAULT_GATEWAY_TIMEOUT_S + 3 * timeout if case == "no_verify_share" else 540.0
    )
    repos = [gateway.slug(repo.name) for repo in scope.pr_repositories]
    follow_up = gateway.FakeGateway(
        {repos[-1]: [gateway.fact(9, f"{TICKET}: follow-up", "branch")]}
    )
    clear = gateway.FakeGateway()

    def ticket(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        if case == "wrong_ticket_readback" and "transition" in events:
            call.field = "result.ticket_id"
            call.value = "OMN-2"
        events.append(request.operation.value)
        answer = call(request)
        if request.operation.value == "transition" and case != "reopened":
            call.state = request.state
        return answer

    def read(request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        nonlocal elapsed
        events.append(request.repo)
        if case == "watcher_conflict":
            return follow_up.read(request)
        if "verify" in events:
            if case == "out_of_time":
                elapsed = budget - DEFAULT_GATEWAY_TIMEOUT_S
            if request.repo == repos[-1]:
                if case == "opened_during_verify":
                    return follow_up.read(request)
                if case == "truncated":
                    return clear.read(request).model_copy(update={"truncated": True})
                if case == "unavailable":
                    raise GatewayReadError("no answer")
                if case == "wrong_repo":
                    return clear.read(request).model_copy(update={"repo": repos[0]})
                if case == "missing_prs":
                    return ModelOpenPrFactsResult(repo=request.repo, truncated=False)
                if case == "short_page":
                    return clear.read(request).model_copy(update={"total_count": 1})
                if case == "duplicate":
                    row = gateway.fact(17, "unrelated", "branch")
                    return ModelOpenPrFactsResult(
                        repo=request.repo,
                        prs=[row, row],
                        total_count=2,
                        truncated=False,
                    )
                if case == "late_answer":
                    # A comment and transition would fit, but their readback would not.
                    elapsed = budget - 2 * timeout
        return clear.read(request)

    def verify(ticket_id: str, execution_audience: str) -> ModelCloserVerifyReading:
        events.append("verify")
        return ModelCloserVerifyReading(
            ticket_id=ticket_id,
            ran=True,
            total_checks=1,
            verified_count=1,
            behavior_proving_count=1,
            bound_criteria=("AC1",),
            contract_repository=gateway.slug("omnimarket"),
            criteria_revision=criteria_revision(BODY),
            head_revision=gateway.SHA,
            exercises_running_system=True,
        )

    monkeypatch.setattr(bound_profile, "bus_ticket_call", lambda **_: ticket)
    monkeypatch.setattr(HandlerGatewayReadClient, "read", staticmethod(read))
    monkeypatch.setattr(DodVerifyReader, "verify", staticmethod(verify))
    handler = scheduled.HandlerTicketCloserScheduled(
        schedule=schedule,
        environ={"TEST_HOME": str(tmp_path)},
        run_budget_seconds=budget,
        monotonic=lambda: elapsed,
    )
    result = await handler.handle(tick(now))
    assert result is not None
    if case == "stale_watcher":
        assert not result.candidates_read
        assert reason in result.unread_reason
        assert result.flipped == 0
        assert events == []
        return
    assert result.examined == 1
    outcome = result.outcomes[0]
    assert outcome.ticket_id == TICKET
    assert result.flipped == int(case == "clear")
    assert reason in outcome.reason
    if case == "no_verify_share":
        assert outcome.action == EnumCloserAction.VERIFY_NOT_RUN
        assert "verify" not in events
        assert "comment" not in events
        assert "transition" not in events
        return
    after_verify = events[events.index("verify") + 1 :]
    assert {req.ticket_id for req in call.requests} == {TICKET}
    if case in {"clear", "reopened", "wrong_ticket_readback"}:
        assert after_verify == [*repos, "comment", "transition", "read"]
        assert outcome.action is (
            EnumCloserAction.FLIPPED_DONE
            if case == "clear"
            else EnumCloserAction.WRITE_REFUSED
        )
    else:
        assert outcome.action is EnumCloserAction.HELD
        assert "comment" not in events
        assert "transition" not in events
        if case == "out_of_time":
            assert after_verify == repos[:1]
