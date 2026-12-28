# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The check right before the write stops only a draft or a grant (OMN-28628)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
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
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    FixedGateFacts,
    pending_command,
)

pytestmark = pytest.mark.unit

_SCENARIOS = ["arm_auto_merge_200", "arm_auto_merge_clean_merges", "enqueue_200"]


@pytest.fixture(autouse=True)
def _enforce(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")


async def _send(
    scenario: str, facts: FixedGateFacts, **policy: Any
) -> tuple[Any, FakeGithubLandingTransport]:
    command = _command(scenario)
    recorded = load_scenario(scenario)
    if policy:
        first, *rest = recorded.exchanges
        body = dict(first.response.body or {})
        data = dict(body["data"])
        repository = dict(data["repository"])
        pr = dict(repository["pullRequest"])
        if "labels" in policy:
            pr["labels"] = {"nodes": [{"name": n} for n in policy.pop("labels")]}
        pr.update(policy)
        repository["pullRequest"] = pr
        data["repository"] = repository
        body["data"] = data
        response = first.response.model_copy(update={"body": body})
        recorded = recorded.model_copy(
            update={
                "exchanges": (
                    first.model_copy(update={"response": response}),
                    *rest,
                )
            }
        )
    transport = FakeGithubLandingTransport(recorded)
    result = await HandlerPrLandingGithubEffect(
        transport,
        gate_facts_factory=lambda _: facts,
        command_pending=pending_command(command),
    ).handle(command)
    return result, transport


def _hold(scenario: str) -> ModelPrLandingLedgerHold:
    cmd = _command(scenario)
    return ModelPrLandingLedgerHold(
        hold_id="row-1", pr=f"{cmd.repository.split('/')[-1]}#{cmd.pr_number}"
    )


@pytest.mark.parametrize("scenario", _SCENARIOS)
async def test_hold_row_stops_no_merge_before_the_write(scenario: str) -> None:
    facts = FixedGateFacts(holds=(_hold(scenario),), pass_every_head=True)
    result, transport = await _send(scenario, facts)
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    transport.assert_drained()
    assert result.holds_without_force == ("hold_row:row-1",)


@pytest.mark.parametrize("scenario", _SCENARIOS)
@pytest.mark.parametrize(
    ("policy", "marker"),
    [
        pytest.param({"title": "WIP thing"}, "title_marker:WIP", id="title"),
        pytest.param(
            {"labels": ("do-not-merge",)}, "label_marker:do-not-merge", id="label"
        ),
    ],
)
async def test_marker_stops_no_merge_before_the_write(
    scenario: str, policy: dict[str, Any], marker: str
) -> None:
    result, transport = await _send(
        scenario, FixedGateFacts(pass_every_head=True), **dict(policy)
    )
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    transport.assert_drained()
    assert result.holds_without_force == (marker,)


@pytest.mark.parametrize("scenario", _SCENARIOS)
async def test_only_draft_or_grant_holds_a_draft_before_the_write(
    scenario: str,
) -> None:
    result, transport = await _send(
        scenario,
        FixedGateFacts(pass_every_head=True),
        isDraft=True,
        labels=("do-not-merge",),
    )
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.reason.value == "draft"
    assert len(transport.sent) == 1


@pytest.mark.parametrize("scenario", _SCENARIOS)
async def test_only_draft_or_grant_holds_a_grant_before_the_write(
    scenario: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = replace(
        load_contract_config(), grant_free_repos=frozenset(), grant_base="dev"
    )
    monkeypatch.setattr(mutation_gate, "load_contract_config", lambda: config)
    result, transport = await _send(scenario, FixedGateFacts(pass_every_head=True))
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == "grant_required"
    assert len(transport.sent) == 1


@pytest.mark.parametrize("scenario", _SCENARIOS)
@pytest.mark.parametrize(
    ("facts", "reason"),
    [
        pytest.param(FixedGateFacts(), "lab_pass_missing", id="no_lab_proof"),
        pytest.param(
            FixedGateFacts(unreadable="down"),
            "ledger_holds_unknown",
            id="unread_facts",
        ),
    ],
)
async def test_only_draft_or_grant_holds_and_missing_proof_still_stops(
    scenario: str, facts: FixedGateFacts, reason: str
) -> None:
    result, transport = await _send(scenario, facts)
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert result.detail == reason
    assert len(transport.sent) == 1
