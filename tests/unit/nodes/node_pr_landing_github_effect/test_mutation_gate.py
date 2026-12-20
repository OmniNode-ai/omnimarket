# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A recovered arm still needs authority at the point of mutation."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from pydantic import ValidationError

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    ModelPrLandingGateFacts,
    ModelPrLandingLedgerHold,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import mutation_gate
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import (
    FakeGithubLandingTransport,
    load_scenario,
)
from tests.unit.nodes.node_pr_landing_github_effect.test_clean_pr_merges_omn_20866 import (
    _command,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import FixedGateFacts

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "scenario", ["arm_auto_merge_200", "arm_auto_merge_clean_merges", "enqueue_200"]
)
@pytest.mark.parametrize(
    "change",
    [
        "none",
        "dry_run",
        "report_only",
        "outside_scope",
        "during_read",
        "kill_switch",
        "wave_cap",
        "dry_run_operation",
    ],
)
async def test_recovered_command_requires_current_lane_authority(
    scenario: str, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")
    command = _command(scenario)
    recorded = load_scenario(scenario)
    if change == "dry_run":
        monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "dry_run")
    elif change == "report_only":
        monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "report_only")
    elif change == "outside_scope":
        command = command.model_copy(update={"repository": "OmniNode-ai/other"})
        # Keep the same green PR and head in a repository outside the canary.
        first, *rest = recorded.exchanges
        policy = first.model_copy(update={"request": command.to_http_requests()[0]})
        recorded = recorded.model_copy(update={"exchanges": (policy, *rest)})
    elif change in {"kill_switch", "wave_cap", "dry_run_operation"}:
        config = load_contract_config()
        if change == "dry_run_operation":
            config = replace(
                config,
                dry_run_operations=config.dry_run_operations | {command.operation},
            )
        else:
            update = {change: True if change == "kill_switch" else 0}
            config = replace(
                config, arm_policy=config.arm_policy.model_copy(update=update)
            )
        monkeypatch.setattr(mutation_gate, "load_contract_config", lambda: config)

    class Facts(FixedGateFacts):
        async def read(
            self, repository: str, pr_number: int, head_sha: str, now: datetime
        ) -> ModelPrLandingGateFacts:
            facts = await super().read(repository, pr_number, head_sha, now)
            if change == "during_read":
                monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "dry_run")
            return facts

    transport = FakeGithubLandingTransport(recorded)
    facts = Facts(pass_every_head=True)
    result = await HandlerPrLandingGithubEffect(
        transport, gate_facts_factory=lambda _: facts
    ).handle(command)
    if change == "none":
        transport.assert_drained()
        assert isinstance(result, ModelPrLandingGithubCompleted)
        return
    assert transport.sent == [recorded.exchanges[0].request]
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.correlation_id == command.correlation_id
    assert result.reason.value == "gate_withheld"
    assert result.detail == "mutation_not_authorized"


@pytest.mark.parametrize(
    "scenario", ["arm_auto_merge_200", "arm_auto_merge_clean_merges", "enqueue_200"]
)
async def test_no_projection_cannot_authorize_an_old_command(
    scenario: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = load_contract_config().gate_facts
    assert rules is not None
    monkeypatch.delenv(rules.dsn_env, raising=False)
    transport = FakeGithubLandingTransport.for_scenario(scenario)
    result = await HandlerPrLandingGithubEffect(transport).handle(_command(scenario))
    assert len(transport.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.reason.value == "gate_withheld"
    assert result.detail == "ledger_holds_unknown"


@pytest.mark.parametrize(
    "scenario", ["arm_auto_merge_200", "arm_auto_merge_clean_merges", "enqueue_200"]
)
async def test_hold_arrives_after_policy_read(scenario: str) -> None:
    cmd = _command(scenario)
    facts = FixedGateFacts(pass_every_head=True)

    class HoldAfterRead(FakeGithubLandingTransport):
        async def send(
            self, request: ModelGithubHttpRequest
        ) -> ModelGithubHttpResponse:
            result = await super().send(request)
            facts.holds = (
                ModelPrLandingLedgerHold(
                    hold_id="private-id",
                    pr=f"{cmd.repository.split('/')[-1]}#{cmd.pr_number}",
                ),
            )
            return result

    transport = HoldAfterRead.for_scenario(scenario)
    result = await HandlerPrLandingGithubEffect(
        transport, gate_facts_factory=lambda _: facts
    ).handle(cmd)
    assert len(transport.sent) == 1
    assert facts.reads == [(cmd.repository, cmd.pr_number, cmd.head_sha)]
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.reason.value == "gate_withheld"
    assert result.detail == "ledger_hold_in_force"
    assert "private-id" not in result.model_dump_json()
    for invalid in (
        {"pr_state": None},
        {"pr_number": cmd.pr_number + 1},
        {"head_sha": "f" * 40},
        {"detail": "private-id"},
        {"operation": "read_pr_state"},
    ):
        with pytest.raises(ValidationError):
            ModelPrLandingGithubFailed.model_validate(
                {**result.model_dump(), **invalid}
            )


@pytest.mark.parametrize(
    "scenario",
    [
        "arm_auto_merge_already_armed",
        "enqueue_already_queued",
        "arm_auto_merge_refused_head_moved",
        "arm_auto_merge_refused_hold_label",
    ],
)
async def test_reconcile_before_rechecking(scenario: str) -> None:
    transport = FakeGithubLandingTransport.for_scenario(scenario)
    facts = FixedGateFacts(raise_on_read=True)
    await HandlerPrLandingGithubEffect(
        transport, gate_facts_factory=lambda _: facts
    ).handle(_command(scenario))
    transport.assert_drained()
    assert facts.reads == []


@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        (FixedGateFacts(), "lab_pass_missing"),
        (FixedGateFacts(raise_on_read=True), "ledger_holds_unknown"),
        (FixedGateFacts(unreadable="private-error"), "ledger_holds_unknown"),
    ],
)
async def test_missing_or_unavailable_facts(facts: FixedGateFacts, reason: str) -> None:
    name = "arm_auto_merge_clean_merges"
    transport = FakeGithubLandingTransport.for_scenario(name)
    result = await HandlerPrLandingGithubEffect(
        transport, gate_facts_factory=lambda _: facts
    ).handle(_command(name))
    assert len(transport.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == reason
    assert "private-error" not in result.model_dump_json()


@pytest.mark.parametrize(
    "field",
    ["pr_number", "repository", "head_sha", "read_at", "ledger_newest_projected_at"],
)
async def test_a_different_or_stale_read_cannot_authorize(field: str) -> None:
    class Stale(FixedGateFacts):
        async def read(
            self, repository: str, pr_number: int, head_sha: str, now: datetime
        ) -> ModelPrLandingGateFacts:
            facts = await super().read(repository, pr_number, head_sha, now)
            change = {
                "pr_number": pr_number + 1,
                "repository": "other/repo",
                "head_sha": "b" * 40,
                "read_at": now - timedelta(minutes=1),
                "ledger_newest_projected_at": now - timedelta(days=1),
            }
            return facts.model_copy(update={field: change[field]})

    name = "arm_auto_merge_clean_merges"
    transport = FakeGithubLandingTransport.for_scenario(name)
    result = await HandlerPrLandingGithubEffect(
        transport, gate_facts_factory=lambda _: Stale(pass_every_head=True)
    ).handle(_command(name))
    assert len(transport.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == "ledger_holds_unknown"


async def test_slow_read_cannot_renew_expired_facts() -> None:
    rules = load_contract_config().gate_facts
    assert rules is not None
    delay = rules.ledger_freshness_bound.total_seconds() + 1
    ticks = [2000000000.0]

    class Delayed(FixedGateFacts):
        async def read(
            self, repository: str, pr_number: int, head_sha: str, now: datetime
        ) -> ModelPrLandingGateFacts:
            facts = await super().read(repository, pr_number, head_sha, now)
            ticks[0] += delay
            return facts

    name = "arm_auto_merge_clean_merges"
    transport = FakeGithubLandingTransport.for_scenario(name)
    result = await HandlerPrLandingGithubEffect(
        transport,
        gate_facts_factory=lambda _: Delayed(pass_every_head=True),
        clock=lambda: ticks[0],
    ).handle(_command(name))
    assert len(transport.sent) == 1
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == "ledger_holds_unknown"


async def test_case_variant_still_requires_proof() -> None:
    cmd = _command("arm_auto_merge_clean_merges")
    rules = load_contract_config().gate_facts
    assert rules is not None
    assert rules.requires_lab_proof(cmd.repository.swapcase())
    reason = await mutation_gate.mutation_refusal(
        cmd.repository.swapcase(),
        cmd.pr_number,
        cmd.required_head_sha(),
        operation=cmd.operation,
        clock=lambda: 2_000_000_000.0,
        reader_factory=lambda _: FixedGateFacts(),
    )
    assert reason == "mutation_not_authorized"


async def test_policy_read_for_different_pr_is_refused() -> None:
    from copy import deepcopy

    class DifferentPR(FakeGithubLandingTransport):
        async def send(
            self, request: ModelGithubHttpRequest
        ) -> ModelGithubHttpResponse:
            response = await super().send(request)
            if len(self.sent) == 1:
                body = deepcopy(response.body)
                assert body is not None
                data = body["data"]
                assert isinstance(data, dict)
                data["repository"]["pullRequest"]["number"] += 1
                return response.model_copy(update={"body": body})
            return response

    name = "arm_auto_merge_clean_merges"
    facts = FixedGateFacts(pass_every_head=True)
    transport = DifferentPR.for_scenario(name)
    result = await HandlerPrLandingGithubEffect(
        transport, gate_facts_factory=lambda _: facts
    ).handle(_command(name))
    assert len(transport.sent) == 1
    assert not facts.reads
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.reason.value == "validation_failed"
