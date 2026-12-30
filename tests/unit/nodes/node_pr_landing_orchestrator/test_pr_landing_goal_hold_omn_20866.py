# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lander never arms a pull request the goal rule holds (OMN-20866).

The pull requests are recorded ones (tests/fixtures/pr_landing/goal_hold_omn_20866.json):
two the live controller held with ``goal_paused:unlisted`` and one it landed. Their
checks are stated green here, the case in which the arm gate alone would arm all three.
The goal judgments are not hand-written: the real watcher facts handler runs the one
goal-scope admission rule over the recorded state and the lander reads what it publishes.
The ticket parents are stand-ins chosen to give the recorded controller answer.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import BaseModel, ValidationError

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
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubOperation,
    ModelGithubCheckRunFact,
    ModelGithubPrStateFact,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import (
    EnumPrLandingState,
    ModelPrLandingTransitioned,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingObservedPrompt,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    CONTRACT_PATH,
    PrLandingContractConfigError,
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.handler_pr_landing_watcher_facts import (
    HandlerPrLandingWatcherFacts,
    InMemoryLandingFactsSink,
    default_overlay,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.handlers.watcher_facts_ports import (
    GoalRuleOff,
    InMemoryWatcherFactsPublisher,
    InMemoryWatcherStateSource,
)
from omnimarket.nodes.node_pr_landing_watcher_facts_effect.models.model_watcher_facts import (
    ModelWatcherFactsRequest,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    NODE_ID,
    T0,
    answer,
    only_request,
    passing_gate_facts,
    requests_in,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
GOAL_TOPIC = "onex.evt.omnimarket.pr-landing-goal-judged.v1"
_FIXTURE = (
    Path(__file__).resolve().parents[3] / "fixtures/pr_landing/goal_hold_omn_20866.json"
)
_RECORDED: dict[int, dict[str, Any]] = {
    pr["facts"]["number"]: pr
    for pr in json.loads(_FIXTURE.read_text("utf-8"))["pull_requests"]
}
HELD = (8727, 8690)
LISTED = 8645
_PARENTS = {"OMN-26636": "OMN-1", "OMN-27928": None, "OMN-28118": None}


class _Goal:
    """The producer's goal inputs; the admission itself is the real handler."""

    def declared_write_logins(self) -> frozenset[str]:
        return frozenset({"onexbot-occ-writer[bot]"})

    def admission_request(
        self, candidates: dict[str, ModelGoalCandidate]
    ) -> ModelGoalScopeAdmissionRequest:
        return ModelGoalScopeAdmissionRequest(
            candidates=candidates,
            rule=ModelGoalTicketRule(
                roots=frozenset({"OMN-1"}),
                endpoint="https://linear.invalid/graphql",
                cache_seconds=60,
                reads_per_tick=10,
                read_timeout_seconds=5,
                max_depth=3,
            ),
            ticket_facts={
                ticket: ModelTicketFacts(parent=parent)
                for ticket, parent in _PARENTS.items()
            },
        )

    def admit(
        self, request: ModelGoalScopeAdmissionRequest
    ) -> ModelGoalScopeAdmissionResult:
        return HandlerGoalScopeAdmission().handle(request)


def _produce(
    pr: int, *, minutes: float = -0.5, goal: Any = None, topic: str | None = GOAL_TOPIC
) -> list[dict[str, Any]]:
    """One real watcher facts pass; the goal judgments it published, as bus payloads."""
    tick = T0 + timedelta(minutes=minutes)
    recorded = _RECORDED[pr]
    state = {
        "last_tick": tick.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "branches": {"omnimarket@dev": {"sha": "b" * 40}},
        "prs": {f"omnimarket#{pr}": {"facts": recorded["facts"]}},
    }
    publisher = InMemoryWatcherFactsPublisher()
    overlay = default_overlay().model_copy(
        update={"repositories": ("omnimarket",), "goal_judged_topic": topic}
    )
    HandlerPrLandingWatcherFacts(
        overlay=overlay,
        state_source=InMemoryWatcherStateSource(state),
        sink=InMemoryLandingFactsSink(),
        publisher=publisher,
        now=lambda: tick + timedelta(seconds=1),
        goal_admission=_Goal() if goal is None else goal,
        lab_rule=load_head_lab_line_rule(),
    ).handle(ModelWatcherFactsRequest(correlation_id=uuid4()))
    return [
        event.model_dump(mode="json")
        for published, event in publisher.published
        if published == GOAL_TOPIC
    ]


def _judged(payload: dict[str, Any]) -> Any:
    """The lander's read of one published payload."""
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
        ModelPrLandingGoalJudgedIngress,
    )

    return ModelPrLandingGoalJudgedIngress.model_validate(payload)


class _Lander:
    """The handler as the runtime builds it from its contract, for one recorded PR."""

    def __init__(self, pr: int) -> None:
        self.pr = pr
        self.facts = _RECORDED[pr]["facts"]
        self.store = InMemoryPrLandingRowStore()
        self.handler = HandlerPrLandingOrchestrator(
            store=self.store, gate_facts=passing_gate_facts()
        )

    def observed(self, minutes: float = 0) -> ModelPrLandingObservedPrompt:
        return ModelPrLandingObservedPrompt.model_validate(
            {
                "repo": "omnimarket",
                "pr_number": self.pr,
                "state": "open",
                "head_sha": self.facts["head_sha"],
                "observed_at": T0 + timedelta(minutes=minutes),
            }
        )

    async def deliver(self, payloads: list[dict[str, Any]]) -> list[BaseModel]:
        emitted: list[BaseModel] = []
        for payload in payloads:
            emitted += await self.handler.handle(_judged(payload))
        return emitted

    def pr_read(
        self, request: ModelPrLandingGithubRequest, merge_state: str = "clean"
    ) -> ModelPrLandingGithubCompletedIngress:
        state = ModelGithubPrStateFact.model_validate(
            {
                "pr_number": self.pr,
                "head_sha": self.facts["head_sha"],
                "base_ref": self.facts["base"],
                "base_sha": "a" * 40,
                "state": "open",
                "merged": False,
                "draft": False,
                "title": self.facts["title"],
                "labels": (),
                "auto_merge_armed": False,
                "pr_node_id": NODE_ID,
                "mergeable_state": merge_state,
            }
        )
        return answer(request, pr_state=state)

    def green_checks(
        self, request: ModelPrLandingGithubRequest
    ) -> ModelPrLandingGithubCompletedIngress:
        """Every required context of the recorded base, completed success."""
        required = tuple(_RECORDED[self.pr]["required_contexts"])
        runs = tuple(
            ModelGithubCheckRunFact(
                check_run_id=1000 + index,
                name=name,
                status="completed",
                conclusion="success",
                head_sha=self.facts["head_sha"],
                details_url=f"https://github.com/{REPO}/actions/runs/1/job/{1000 + index}",
                app_slug="github-actions",
                check_suite_id=None,
            )
            for index, name in enumerate(required)
        )
        return answer(request, check_runs=runs).model_copy(
            update={"required_contexts": required}
        )

    async def to_head_read(
        self,
        payloads: list[dict[str, Any]],
        *,
        merge_state: str = "clean",
    ) -> ModelPrLandingGithubRequest:
        read = only_request(await self.handler.handle(self.observed()))
        assert requests_in(await self.deliver(payloads)) == []
        head_read = only_request(
            await self.handler.handle(self.pr_read(read, merge_state))
        )
        assert head_read.operation is EnumPrLandingGithubOperation.READ_HEAD_CHECKS
        return head_read

    async def green(
        self, payloads: list[dict[str, Any]], *, merge_state: str = "clean"
    ) -> list[BaseModel]:
        head_read = await self.to_head_read(payloads, merge_state=merge_state)
        return await self.handler.handle(self.green_checks(head_read))

    async def write_refusal(self) -> str | None:
        row, _ = await self.store.load(f"{REPO}#{self.pr}")
        assert row is not None
        return row.write_refusal


def _transitions(emitted: list[BaseModel]) -> list[ModelPrLandingTransitioned]:
    return [e for e in emitted if isinstance(e, ModelPrLandingTransitioned)]


def _arms(emitted: list[BaseModel]) -> list[ModelPrLandingGithubRequest]:
    return [
        r
        for r in requests_in(emitted)
        if r.operation
        in (
            EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
            EnumPrLandingGithubOperation.ENQUEUE,
        )
    ]


def _assert_withheld(emitted: list[BaseModel], code: str) -> str:
    assert _arms(emitted) == []
    (transition,) = _transitions(emitted)
    assert transition.to_state is EnumPrLandingState.CHECKS_PENDING
    assert transition.withheld_reason is not None
    assert transition.withheld_reason.startswith(f"{code}: ")
    return transition.withheld_reason


# ------------------------------------------------------------- recorded PRs, seam


@pytest.mark.parametrize("pr", HELD)
async def test_enforce_goal_a_recorded_held_pr_is_never_armed(pr: int) -> None:
    assert _RECORDED[pr]["controller_reason"] == "gated:goal_paused:unlisted"
    emitted = await _Lander(pr).green(_produce(pr))
    reason = _assert_withheld(emitted, "goal_held")
    assert "under no goal root" in reason


async def test_enforce_goal_a_recorded_listed_pr_reaches_ready_then_armed() -> None:
    lander = _Lander(LISTED)
    payloads = _produce(LISTED)
    assert len(payloads) == 1
    contract = yaml.safe_load(CONTRACT_PATH.read_text("utf-8"))
    assert GOAL_TOPIC in contract["event_bus"]["subscribe_topics"]
    emitted = await lander.green(payloads)
    assert [t.to_state for t in _transitions(emitted)] == [EnumPrLandingState.READY]
    (arm,) = _arms(emitted)
    assert arm.head_sha == lander.facts["head_sha"]
    armed = await lander.handler.handle(answer(arm))
    assert [t.to_state for t in _transitions(armed)] == [EnumPrLandingState.ARMED]


# ------------------------------------------------- no answer never means allowed


async def test_enforce_goal_with_no_fact_nothing_is_armed() -> None:
    _assert_withheld(await _Lander(LISTED).green([]), "goal_unknown")


async def test_enforce_goal_a_fact_older_than_its_bound_is_refused() -> None:
    emitted = await _Lander(LISTED).green(_produce(LISTED, minutes=-20))
    assert "goal_unknown: too_old" in _assert_withheld(emitted, "goal_unknown")


async def test_enforce_goal_a_fact_of_another_head_is_refused() -> None:
    (payload,) = _produce(LISTED)
    emitted = await _Lander(LISTED).green([payload | {"head_sha": "9" * 40}])
    assert "goal_unknown: other_head" in _assert_withheld(emitted, "goal_unknown")


@pytest.mark.parametrize(
    "change",
    [
        {"verdict": None},
        {"verdict": "maybe"},
        {"observed_at": "2026-12-23T17:00:00"},
        {"head_sha": "abc"},
        {"surprise": 1},
    ],
)
async def test_enforce_goal_a_malformed_fact_is_refused(
    change: dict[str, Any],
) -> None:
    (payload,) = _produce(LISTED)
    lander = _Lander(LISTED)
    head_read = await lander.to_head_read([])
    with pytest.raises(ValidationError):
        await lander.deliver([payload | change])
    emitted = await lander.handler.handle(lander.green_checks(head_read))
    _assert_withheld(emitted, "goal_unknown")


async def test_enforce_goal_an_older_fact_does_not_replace_a_newer_one() -> None:
    (held,) = _produce(8727, minutes=-0.5)
    stale_admit = held | {
        "verdict": "admitted",
        "observed_at": (T0 - timedelta(minutes=2)).isoformat(),
    }
    emitted = await _Lander(8727).green([held, stale_admit])
    _assert_withheld(emitted, "goal_held")


# -------------------------------------------- judged again before the arm is sent


async def _ready_with_the_arm_queued(lander: _Lander) -> ModelPrLandingGithubRequest:
    """READY with the arm behind a PR read: a watcher prompt came mid check read."""
    head_read = await lander.to_head_read(_produce(lander.pr))
    assert requests_in(await lander.handler.handle(lander.observed(0.1))) == []
    emitted = await lander.handler.handle(lander.green_checks(head_read))
    assert [t.to_state for t in _transitions(emitted)] == [EnumPrLandingState.READY]
    read = only_request(emitted)
    assert read.operation is EnumPrLandingGithubOperation.READ_PR_STATE
    return read


async def test_enforce_goal_the_queued_arm_of_a_still_admitted_pr_is_sent() -> None:
    lander = _Lander(LISTED)
    read = await _ready_with_the_arm_queued(lander)
    assert len(_arms(await lander.handler.handle(lander.pr_read(read)))) == 1
    assert await lander.write_refusal() is None


async def test_enforce_goal_a_pr_held_after_ready_is_not_armed() -> None:
    lander = _Lander(LISTED)
    read = await _ready_with_the_arm_queued(lander)
    (payload,) = _produce(LISTED, minutes=0.2)
    held = payload | {"verdict": "held", "reason": "the goal was repointed"}
    assert requests_in(await lander.deliver([held])) == []
    assert _arms(await lander.handler.handle(lander.pr_read(read))) == []
    refusal = await lander.write_refusal()
    assert refusal is not None
    assert refusal == "goal_held: the goal was repointed"


async def test_enforce_goal_a_fact_gone_stale_before_the_send_is_not_armed() -> None:
    lander = _Lander(LISTED)
    read = await _ready_with_the_arm_queued(lander)
    assert requests_in(await lander.handler.handle(lander.observed(30))) == []
    # The later prompt queues one more read, which also goes before the arm.
    again = only_request(await lander.handler.handle(lander.pr_read(read)))
    assert again.operation is EnumPrLandingGithubOperation.READ_PR_STATE
    assert _arms(await lander.handler.handle(lander.pr_read(again))) == []
    refusal = await lander.write_refusal()
    assert refusal is not None
    assert refusal.startswith("goal_unknown: ")


# ------------------------------------------------ green but not yet clean (item 4)


async def test_enforce_goal_a_green_unstable_head_is_armed_once_it_reads_clean() -> (
    None
):
    lander = _Lander(LISTED)
    emitted = await lander.green(_produce(LISTED), merge_state="unstable")
    assert [t.to_state for t in _transitions(emitted)] == [
        EnumPrLandingState.CHECKS_PENDING
    ]
    read = only_request(await lander.handler.handle(lander.observed(5)))
    emitted = await lander.handler.handle(lander.pr_read(read, "clean"))
    head_read = only_request(emitted)
    await lander.deliver(_produce(LISTED, minutes=4.9))
    emitted = await lander.handler.handle(lander.green_checks(head_read))
    assert len(_arms(emitted)) == 1


# -------------------------------------------------------------- config, producer


def test_config_goal_the_contract_declares_the_facts_bound() -> None:
    assert load_contract_config().goal_fact_max_age == timedelta(seconds=900)


@pytest.mark.parametrize(
    "block", [None, {}, {"max_age_seconds": 0}, {"max_age_seconds": 1, "x": 1}]
)
def test_config_goal_a_malformed_bound_is_refused(
    block: object, tmp_path: Path
) -> None:
    contract = yaml.safe_load(CONTRACT_PATH.read_text("utf-8"))
    contract["landing_goal_facts"] = block
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract), encoding="utf-8")
    with pytest.raises(PrLandingContractConfigError, match="landing_goal_facts"):
        load_contract_config(path)


def test_enforce_goal_no_rule_or_no_topic_publishes_no_judgment() -> None:
    assert _produce(LISTED, goal=GoalRuleOff()) == []
    assert _produce(LISTED, topic=None) == []
