# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A landing decision or write is refused when its frozen base or head moved (OMN-28008).

Two write paths, both real: the orchestrator freezes (base_ref, base_sha, head_sha) when it
decides to arm and refuses to send the arm once a later read moved a member; the GitHub effect
compares a command's frozen members with its own live read before the mutation.
"""

from __future__ import annotations

import logging
from uuid import uuid4

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.pr_landing_github.model_landing_frozen_triple import (
    ModelLandingFrozenTriple,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubFailureReason,
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    ModelGithubPrStateFact,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)
from tests.unit.nodes.node_pr_landing_github_effect.fake_transport import load_scenario
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    HEAD_1,
    HEAD_2,
    PR,
    REPO,
    T0,
    FixedClassifier,
    admit_goal,
    answer,
    at_t0,
    bound,
    only_request,
    passing_gate_facts,
    pending_command,
    pr_fact,
    prompt,
    requests_in,
)

pytestmark = pytest.mark.unit

BASE_1 = "b" * 40
BASE_2 = "c" * 40
_ARMS = {
    EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
    EnumPrLandingGithubOperation.ENQUEUE,
}


def _fact(base_sha: str) -> ModelGithubPrStateFact:
    return pr_fact().model_copy(
        update={"base_sha": base_sha, "mergeable_state": "clean"}
    )


async def _decide_then_read(
    live_base: str,
) -> list[ModelPrLandingGithubRequest]:
    """Head checks go green while a new read is wanted; the arm waits for that read."""
    handler = HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        classifier=FixedClassifier(),
        store=InMemoryPrLandingRowStore(),
        gate_facts=passing_gate_facts(),
    )
    read = only_request(await handler.handle(prompt()))
    await admit_goal(handler, REPO, PR, HEAD_1)
    head_read = only_request(await handler.handle(answer(read, pr_state=_fact(BASE_1))))
    assert requests_in(await handler.handle(prompt())) == []
    second = only_request(await handler.handle(answer(head_read)))
    assert second.operation is EnumPrLandingGithubOperation.READ_PR_STATE
    return requests_in(await handler.handle(answer(second, pr_state=_fact(live_base))))


async def test_frozen_triple_moved_base_sha_is_refused_and_named(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        sent = await _decide_then_read(BASE_2)
    assert [r for r in sent if r.operation in _ARMS] == []
    assert "frozen triple moved: base_sha" in caplog.text


async def test_frozen_triple_that_still_matches_proceeds() -> None:
    sent = await _decide_then_read(BASE_1)
    (arm,) = [r for r in sent if r.operation in _ARMS]
    assert arm.head_sha == HEAD_1
    assert arm.frozen_base_ref == "dev"


@pytest.mark.parametrize(
    ("live", "moved"),
    [
        (("dev", BASE_1, HEAD_1), ()),
        (("main", BASE_1, HEAD_1), ("base_ref",)),
        (("dev", BASE_2, HEAD_1), ("base_sha",)),
        (("dev", None, HEAD_1), ("base_sha",)),
        (("dev", BASE_1, HEAD_2), ("head_sha",)),
    ],
)
def test_frozen_triple_names_the_moved_member(
    live: tuple[str, str | None, str], moved: tuple[str, ...]
) -> None:
    frozen = ModelLandingFrozenTriple(base_ref="dev", base_sha=BASE_1, head_sha=HEAD_1)
    assert frozen.moved_members(*live) == moved


class _LiveGithub:
    """The recorded arm exchanges, plus a live base branch tip."""

    def __init__(self, base_tip: str) -> None:
        self.base_tip = base_tip
        self.exchanges = list(load_scenario("arm_auto_merge_200").exchanges)
        self.sent: list[ModelGithubHttpRequest] = []

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        if request.method == "GET" and "/branches/" in request.path:
            return self.exchanges[0].response.model_copy(
                update={"body": {"commit": {"sha": self.base_tip}}}
            )
        return self.exchanges.pop(0).response


def _arm_command(base_sha: str) -> ModelPrLandingGithubRequest:
    scenario = load_scenario("arm_auto_merge_200")
    return ModelPrLandingGithubRequest.model_validate(
        {
            **scenario.command,
            "correlation_id": uuid4(),
            "operation": scenario.operation,
            "mode": EnumPrLandingGithubMode.ENFORCE,
            "frozen_base_sha": base_sha,
        }
    )


async def test_frozen_triple_effect_refuses_a_moved_live_base() -> None:
    github = _LiveGithub(base_tip=BASE_2)
    result = await HandlerPrLandingGithubEffect(github).handle(_arm_command(BASE_1))
    assert isinstance(result, ModelPrLandingGithubFailed)
    failed = result
    assert failed.reason is EnumPrLandingGithubFailureReason.BASE_MOVED
    assert "base_sha" in failed.detail
    assert len(github.exchanges) == 1, "the mutation was never sent"


async def test_frozen_triple_effect_proceeds_on_a_matching_live_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The final check before the write (OMN-20866) needs a lane that acts, gate
    # facts and an outstanding request.
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")
    github = _LiveGithub(base_tip=BASE_1)
    command = bound(_arm_command(BASE_1), T0)
    result = await HandlerPrLandingGithubEffect(
        github,
        gate_facts_factory=lambda _: passing_gate_facts(),
        command_pending=pending_command(command, judged_at=T0),
        clock=at_t0,
    ).handle(command)
    assert isinstance(result, ModelPrLandingGithubCompleted)
    completed = result
    assert completed.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    assert github.exchanges == []
