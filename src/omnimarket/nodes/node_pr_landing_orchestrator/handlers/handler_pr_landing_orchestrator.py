# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPrLandingOrchestrator: the PR landing workflow's orchestrator (OMN-19829).

The delegation pattern (node_delegation_orchestrator): one handler instance
serves every route of the contract; each consumed message is one leg against
the ``state_io`` row keyed ``landing_key`` in table ``pr_landing_workflow_state``;
the leg's typed emissions are published by class name through the contract's
``published_events`` (the runtime's in-row outbox publishes them from the
committed row, at least once).

The leg logic is :func:`...orchestration.core.run_leg`. This class only binds it
to a row store under compare-and-set with retry: the runtime's ``state_io``
seam when a dispatch has bound its rows, the in-memory store otherwise.

OMN-20866: by default the config is the contract's ``landing_config`` block
(:mod:`...orchestration.contract_config`) and the head-check classifier is
node_pr_lifecycle_triage_compute's ``classify_head_checks``
(:mod:`...orchestration.head_checks`). The ledger gate facts every green head is
checked against before an arm are read from the lab projections
(:mod:`...orchestration.gate_facts_reader`) the contract's
``landing_gate_facts`` block names.

OMN-20127: the compose runtime calls :meth:`HandlerPrLandingOrchestrator.handle_async`
(it prefers that entrypoint when the class declares it) and publishes the events
of the ``ModelHandlerOutput`` it returns. A bare ``list`` from ``handle`` is a
def-B fan-out sequence, which omnibase_infra ``handler_wiring`` drops while the
fan-out seam flag is off, so without this entrypoint the state_io outbox captured
nothing and every row waited on a GitHub read that was never sent.
"""

from __future__ import annotations

import logging
from typing import Literal
from uuid import UUID, uuid4, uuid5

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput
from pydantic import BaseModel

from omnimarket.events.pr_head_check.enum_head_check_verdict import EnumHeadCheckVerdict
from omnimarket.events.pr_head_check.model_head_check_attempt import (
    ModelHeadCheckAttempt,
)
from omnimarket.events.pr_head_check.model_head_check_verdict import (
    ModelHeadCheckVerdict,
)
from omnimarket.events.pr_landing_github.model_github_check_run_fact import (
    ModelGithubCheckRunFact,
)
from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_orchestrator.container.container_inmemory import (
    bind_reducer,
    bind_row_store,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
    PrLandingOrchestratorInput,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingCheckRunRef,
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
    PrLandingOrchestratorConfig,
    PrLandingOrchestratorPorts,
    PrLandingStepResult,
    run_leg,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts_reader import (
    ProjectionGateFactsReader,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.head_checks import (
    TriageHeadCheckClassifier,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.outbox import (
    PR_LANDING_NAMESPACE,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.ports import (
    ProtocolPrLandingArmGate,
    ProtocolPrLandingGateFacts,
    ProtocolPrLandingHeadCheckClassifier,
    ProtocolPrLandingReducer,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    ProtocolPrLandingRowStore,
    read_active_state_io_rows,
    run_with_cas_retry,
)
from omnimarket.nodes.node_pr_landing_orchestrator.state_codec import (
    shared_state_io_store,
)

logger = logging.getLogger(__name__)
_MERGE_STATES_NOT_SETTLED = frozenset({"unknown", "blocked", "unstable"})


class HandlerPrLandingOrchestrator:
    """One leg per consumed message, under the row's compare-and-set."""

    def __init__(
        self,
        *,
        reducer: ProtocolPrLandingReducer | None = None,
        arm_gate: ProtocolPrLandingArmGate | None = None,
        classifier: ProtocolPrLandingHeadCheckClassifier | None = None,
        config: PrLandingOrchestratorConfig | None = None,
        store: ProtocolPrLandingRowStore | None = None,
        gate_facts: ProtocolPrLandingGateFacts | None = None,
    ) -> None:
        # OMN-20866: the contract's landing_config, not a code default, decides
        # each repository's mode; an explicit config is for tests only.
        self._config = config if config is not None else load_contract_config()
        gate = self._config.gate_facts
        if gate_facts is None and gate is not None:
            gate_facts = ProjectionGateFactsReader(gate)
        self._classifier = (
            classifier if classifier is not None else TriageHeadCheckClassifier()
        )
        self._ports = PrLandingOrchestratorPorts(
            reducer=reducer if reducer is not None else bind_reducer(),
            arm_gate=arm_gate if arm_gate is not None else HandlerPrArmGate(),
            classify_head_checks=self._classify_head_checks,
            gate_facts=gate_facts,
        )
        self._local_store: ProtocolPrLandingRowStore = (
            store if store is not None else bind_row_store()
        )

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["ORCHESTRATOR"]:
        return "ORCHESTRATOR"

    @staticmethod
    def _cancelled_twin(
        completed: ModelPrLandingGithubCompletedIngress,
    ) -> ModelGithubCheckRunFact | None:
        """Find a required cancelled workflow run above its passing twin.

        Job start times can tie and job IDs can order the copies differently
        from workflow IDs. Every copy of the highest run must still be cancelled.
        """
        required = set(completed.required_contexts or ())
        by_name: dict[str, list[ModelGithubCheckRunFact]] = {}
        for check in completed.check_runs:
            if check.name in required:
                if check.head_sha != completed.head_sha:
                    return None
                by_name.setdefault(check.name, []).append(check)

        candidates: list[ModelGithubCheckRunFact] = []
        for copies in by_name.values():
            if any(c.run_id is None for c in copies):
                continue
            latest = max(copies, key=lambda c: (c.run_id or 0, c.run_attempt or 1))
            if any(
                c.status != "completed" or c.conclusion != "cancelled"
                for c in copies
                if c.run_id == latest.run_id
            ):
                continue
            if any(
                c.status == "completed" and c.conclusion == "success" for c in copies
            ):
                candidates.append(latest)
        return max(candidates, key=lambda c: (c.run_id or 0, c.name), default=None)

    async def _classify_head_checks(
        self,
        message: ModelPrLandingGithubCompletedIngress,
        row: ModelPrLandingWorkflowRow,
    ) -> tuple[ModelPrLandingWorkflowRow, ModelHeadCheckVerdict]:
        """Resolve the verdict and its workflow references from the same head read."""
        verdict = await self._classifier.classify(message, row)
        if verdict.verdict is not EnumHeadCheckVerdict.GREEN:
            return row, verdict

        state = (row.merge_state_status or "").lower()
        served = row.base_ref in self._config.served_base_refs
        if state == "blocked" and served:
            # The workflow matched the read to the current landing head.
            assert row.landing is not None
            twin = self._cancelled_twin(message)
            if twin is not None and twin.name not in row.landing.budgets.rerun_checks:
                # Pin both the rerun and its attempt to the cancellation.
                assert twin.run_id is not None
                target = ModelPrLandingCheckRunRef(check=twin.name, run_id=twin.run_id)
                refs = tuple(
                    target if r.check == twin.name else r for r in row.check_runs
                )
                attempt = ModelHeadCheckAttempt(
                    check=twin.name, attempt=twin.run_attempt or 1
                )
                return row.model_copy(update={"check_runs": refs}), verdict.model_copy(
                    update={
                        "verdict": EnumHeadCheckVerdict.CANCELLED,
                        "rerun_checks": (twin.name,),
                        "check_attempts": (attempt,),
                    }
                )

        # A retarget can leave the PR pending on an unserved base without
        # a push. Wait for a served, settled snapshot before arm evidence.
        if state in _MERGE_STATES_NOT_SETTLED or (
            row.base_ref is not None and not served
        ):
            verdict = verdict.model_copy(
                update={"verdict": EnumHeadCheckVerdict.PENDING}
            )
        return row, verdict

    def _store(self) -> ProtocolPrLandingRowStore:
        if read_active_state_io_rows() is not None:
            return shared_state_io_store()
        return self._local_store

    async def handle(self, request: PrLandingOrchestratorInput) -> list[BaseModel]:
        """Apply one message to its PR's landing row; return what to publish."""
        key = request.landing_key

        async def decide(
            row: ModelPrLandingWorkflowRow | None,
        ) -> tuple[ModelPrLandingWorkflowRow | None, PrLandingStepResult]:
            result = await run_leg(row, request, config=self._config, ports=self._ports)
            return result.row, result

        result = await run_with_cas_retry(self._store(), key, decide)
        if result.dropped_reason is not None:
            logger.info(
                "[PR-LANDING] %s %s dropped: %s",
                key,
                type(request).__name__,
                result.dropped_reason,
            )
        return list(result.emitted)

    async def handle_async(
        self, request: PrLandingOrchestratorInput
    ) -> ModelHandlerOutput[None]:
        """Runtime entrypoint: the leg's emissions as publishable handler output.

        The compose runtime publishes ``events`` through the contract's
        ``published_events`` map and, for this ``state_io`` node, captures them
        into the row's outbox in the same compare-and-set (OMN-20127).
        """
        events = await self.handle(request)
        return ModelHandlerOutput.for_orchestrator(
            input_envelope_id=uuid4(),
            correlation_id=_correlation_of(request),
            handler_id="node_pr_landing_orchestrator.workflow",
            events=tuple(events),
        )


def _correlation_of(request: PrLandingOrchestratorInput) -> UUID:
    """The inbound correlation id, or one derived from the landing key."""
    candidate = getattr(request, "correlation_id", None)
    if isinstance(candidate, UUID):
        return candidate
    if isinstance(candidate, str):
        try:
            return UUID(candidate)
        except ValueError:
            pass
    return uuid5(PR_LANDING_NAMESPACE, f"{request.landing_key}|handler-output")


__all__: list[str] = ["HandlerPrLandingOrchestrator"]
