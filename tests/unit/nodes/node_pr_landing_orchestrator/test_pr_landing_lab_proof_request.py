# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A green head that only its missing lab proof stops is asked for, once."""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

import pytest
from pydantic import BaseModel

from omnimarket.models.pr_landing_lab_proof import ModelPrLandingLabProofRequested
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_agent_needed import (
    ModelPrLandingAgentNeeded,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingFactState,
    ModelPrLandingGateFacts,
    ModelPrLandingLabPass,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingLabProofResultIngress,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
    decode_row,
    encode_row,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.enum_head_check_verdict import (
    EnumHeadCheckVerdict,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    HEAD_1,
    HEAD_2,
    KEY,
    PR,
    REPO,
    ArmingGate,
    FixedClassifier,
    FixedGateFacts,
    GoalAdmittedHandler,
    admit_goal,
    answer,
    check_run,
    later,
    pr_fact,
    prompt,
    reconcile,
    requests_in,
)

pytestmark = pytest.mark.unit


class _Lander:
    def __init__(
        self,
        *,
        gate: FixedGateFacts | None = None,
        verdict: EnumHeadCheckVerdict = EnumHeadCheckVerdict.GREEN,
    ) -> None:
        self.store = InMemoryPrLandingRowStore()
        self.gate = gate or FixedGateFacts()
        self.verdict = verdict
        self.restart()
        self.asked: list[ModelPrLandingLabProofRequested] = []
        self.agent: list[ModelPrLandingAgentNeeded] = []
        self.minute = 0

    def restart(self) -> None:
        """A new handler over the same stored rows."""
        self.handler = GoalAdmittedHandler(
            store=self.store,
            gate_facts=self.gate,
            classifier=FixedClassifier(self.verdict),
            arm_gate=ArmingGate(),
        )

    def _keep(self, emitted: list[BaseModel]) -> list[BaseModel]:
        self.asked += [
            e for e in emitted if isinstance(e, ModelPrLandingLabProofRequested)
        ]
        self.agent += [e for e in emitted if isinstance(e, ModelPrLandingAgentNeeded)]
        return emitted

    async def poll(
        self,
        head: str = HEAD_1,
        *,
        draft: bool = False,
        same_repository: bool | None = True,
    ) -> None:
        """One prompt, its PR read and every read that follows it."""
        self.minute += 10
        at = later(self.minute)
        first = await self.handler.handle(
            prompt(at) if self.minute == 10 else reconcile(at, f"t{self.minute}")
        )
        pending = requests_in(self._keep(first))
        for _ in range(8):
            if not pending:
                return
            request = pending.pop(0)
            if request.operation.value == "read_pr_state":
                fact = pr_fact(head=head, draft=draft, same_repository=same_repository)
                reply = answer(request, pr_state=fact)
                await self._admit(head, at)
            elif request.operation.value == "read_head_checks":
                await self._admit(head, at)
                reply = answer(request, check_runs=(check_run("ci", 1, 2, head=head),))
            else:
                return
            pending += requests_in(self._keep(await self.handler.handle(reply)))

    async def _admit(self, head: str, at: datetime) -> None:
        row, _ = await self.store.load(KEY)
        if row is not None:
            await admit_goal(self.handler, REPO, PR, head, at=at)

    async def result(self, outcome: str, head: str = HEAD_1) -> None:
        message = ModelPrLandingLabProofResultIngress.model_validate(
            {
                "correlation_id": str(uuid4()),
                "repository": REPO,
                "pr_number": PR,
                "head_sha": head,
                "outcome": outcome,
                "host": "lab-1",
            }
        )
        self._keep(await self.handler.handle(message))


async def test_missing_proof_is_asked_for_with_repository_number_and_head() -> None:
    lander = _Lander()
    await lander.poll()
    assert [(a.repository, a.pr_number, a.head_sha) for a in lander.asked] == [
        (REPO, PR, HEAD_1)
    ]


@pytest.mark.parametrize(
    "lander",
    [
        _Lander(verdict=EnumHeadCheckVerdict.PENDING),
        _Lander(verdict=EnumHeadCheckVerdict.PRODUCT_FAILED),
        _Lander(gate=FixedGateFacts(unreadable="down")),
        _Lander(gate=FixedGateFacts(lab_heads=(HEAD_1,))),
    ],
    ids=["pending", "red", "unreadable", "proven"],
)
async def test_missing_proof_is_asked_for_only_when_it_alone_stops(
    lander: _Lander,
) -> None:
    await lander.poll()
    assert lander.asked == []


async def test_missing_proof_is_asked_for_never_on_a_draft() -> None:
    lander = _Lander()
    await lander.poll(draft=True)
    assert lander.asked == []


@pytest.mark.parametrize("same_repository", [False, None], ids=["fork", "unread"])
async def test_missing_proof_is_asked_for_never_for_a_fork_head(
    same_repository: bool | None,
) -> None:
    lander = _Lander()
    await lander.poll(same_repository=same_repository)
    assert lander.asked == []


async def test_missing_proof_is_asked_for_not_in_a_repository_without_the_rule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
        PrLandingGateFactsConfig,
    )

    monkeypatch.setattr(
        PrLandingGateFactsConfig, "requires_lab_proof", lambda *_: False
    )
    lander = _Lander()
    await lander.poll()
    assert lander.asked == []


async def test_one_proof_per_head_across_repeats_and_a_restart() -> None:
    lander = _Lander()
    await lander.poll()
    await lander.poll()
    row, _ = await lander.store.load(KEY)
    assert row is not None
    assert decode_row(encode_row(row)).lab_proof_requested == (HEAD_1,)
    lander.restart()
    await lander.poll()
    assert [a.head_sha for a in lander.asked] == [HEAD_1]


async def test_one_proof_per_head_and_a_new_head_is_asked_anew() -> None:
    lander = _Lander()
    await lander.poll()
    await lander.poll(HEAD_2)
    assert [a.head_sha for a in lander.asked] == [HEAD_1, HEAD_2]


async def test_one_proof_per_head_a_failed_one_is_work_not_a_repeat() -> None:
    lander = _Lander()
    await lander.poll()
    await lander.result("failed")
    await lander.result("failed")
    await lander.poll()
    assert [a.head_sha for a in lander.asked] == [HEAD_1]
    assert [(a.head_sha, a.reason.value) for a in lander.agent] == [
        (HEAD_1, "real_red")
    ]


async def test_one_proof_per_head_an_older_head_never_counts() -> None:
    lander = _Lander()
    await lander.poll()
    await lander.poll(HEAD_2)
    await lander.result("failed", HEAD_1)
    row, _ = await lander.store.load(KEY)
    assert row is not None
    assert row.lab_proof is None
    assert lander.agent == []


class _FailedReceipt(FixedGateFacts):
    async def read(
        self, repository: str, pr_number: int, head_sha: str, now: datetime
    ) -> ModelPrLandingGateFacts:
        facts = await super().read(repository, pr_number, head_sha, now)
        failed = ModelPrLandingLabPass(
            source="lab_proof_receipt",
            ref="r1",
            head_sha=head_sha,
            result="FAIL",
            verifier_token="FAIL",
        )
        assert facts.lab_state is EnumPrLandingFactState.KNOWN
        return facts.model_copy(update={"lab_passes": (failed,)})


async def test_one_proof_per_head_a_failed_receipt_is_work_not_a_request() -> None:
    lander = _Lander(gate=_FailedReceipt())
    await lander.poll()
    await lander.poll()
    assert lander.asked == []
    assert len(lander.agent) == 1
