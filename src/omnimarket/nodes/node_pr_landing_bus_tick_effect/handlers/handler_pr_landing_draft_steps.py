# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hand an accepted draft's planned steps to the nodes that act on them (OMN-27838).

handle(ModelDraftStepsRequest) -> ModelDraftStepsResult

The heal node takes a conflicting join; the lab prover node takes the whole test run and the Lab line. A behind
join is the decision's own branch update and is not handed over. Neither node marks a change ready or merges it.
The nodes and the lab state reader are protocols, resolved from the container whoever composes the pass fills.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.landing_decision import (
    EnumLandingDraftStep,
    ModelLandingDraftStep,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_draft_steps import (
    ModelDraftStepsRequest,
    ModelDraftStepsResult,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelPrLandingHealRequest,
    ModelPrLandingHealResult,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.models.model_landing_lab_prover import (
    ModelLandingLabProverRequest,
    ModelLandingLabProverResult,
)

# A heal outcome that used this head's one try; an error, a hold or a deferral is planned again.
HEAL_TRIED = ("healed", "running", "refused")


class ProtocolContractHeal(Protocol):
    def handle(
        self, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult: ...


class ProtocolLabProverStep(Protocol):
    def handle(
        self, request: ModelLandingLabProverRequest
    ) -> ModelLandingLabProverResult: ...


class ProtocolLabStateReader(Protocol):
    def load_state(self) -> dict[str, Any]: ...


class HandlerPrLandingDraftSteps:
    """EFFECT: one tick's hand-over of the planned draft steps."""

    def __init__(self, container: ModelONEXContainer) -> None:
        heal: Any = ProtocolContractHeal
        prover: Any = ProtocolLabProverStep
        lab_state: Any = ProtocolLabStateReader
        self._heal: ProtocolContractHeal = container.get_service(heal)
        self._prover: ProtocolLabProverStep = container.get_service(prover)
        self._lab_state: ProtocolLabStateReader = container.get_service(lab_state)

    def handle(self, request: ModelDraftStepsRequest) -> ModelDraftStepsResult:
        # The join goes first: a healed head has moved, so a prover that raises after it repeats nothing.
        joins, pushes = self._join(request)
        return ModelDraftStepsResult(
            taken=(*joins, *self._prove(request)), pushes=pushes
        )

    def _prove(self, request: ModelDraftStepsRequest) -> list[ModelLandingDraftStep]:
        """Reap finished provers and start one per free repository; the steps in a started job are taken."""
        result = self._prover.handle(
            ModelLandingLabProverRequest(
                state=self._lab_state.load_state(),
                now=request.now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                ledger_path=str(Path(request.ledger_path).expanduser()),
                lab_repos=list(request.lab_repos),
                draft_steps=request.steps,
            )
        )
        leases = result.next_state["leases"]
        started = {
            (str(short), str(head))
            for o in result.outcomes
            if o.kind == "lab_spawn" and o.outcome == "spawned"
            for short, head in leases[o.subject]["members"]
        }
        return [
            s
            for s in request.steps
            if s.step is not EnumLandingDraftStep.JOIN_BASE
            and (s.pr.partition("/")[2], s.head_sha) in started
        ]

    def _join(
        self, request: ModelDraftStepsRequest
    ) -> tuple[list[ModelLandingDraftStep], int]:
        """Heal each conflicting join whose head and base branch the facts name."""
        rows = {p.pr: p for p in request.facts.prs}
        refs: dict[str, tuple[str, str]] = {}
        joins: list[ModelLandingDraftStep] = []
        for step in request.steps:
            row = rows.get(step.pr)
            if (
                step.step is EnumLandingDraftStep.JOIN_BASE
                and step.base_conflict
                and row is not None
                and row.head_ref
                and row.base_ref
            ):
                joins.append(step)
                refs[step.pr.partition("/")[2]] = (row.head_ref, row.base_ref)
        if not joins:
            return [], 0
        result = self._heal.handle(
            ModelPrLandingHealRequest(
                operation="contract_heal",
                targets={},
                head_refs={short: ref for short, (ref, _) in refs.items()},
                bases={short: base for short, (_, base) in refs.items()},
                draft_steps=tuple(joins),
            )
        )
        if result.terminal_failure_cause:
            raise RuntimeError(result.terminal_failure_cause)
        tried = {
            o.subject: o.outcome for o in result.outcomes if o.outcome in HEAL_TRIED
        }
        return (
            [s for s in joins if s.pr.partition("/")[2] in tried],
            sum(outcome == "healed" for outcome in tried.values()),
        )


__all__: list[str] = [
    "HandlerPrLandingDraftSteps",
    "ProtocolContractHeal",
    "ProtocolLabProverStep",
    "ProtocolLabStateReader",
]
