# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The in-memory dependencies the recorded trial's bindings name (OMN-28227).

Each factory takes the run's ``BindingContext``. A "tripwire" double raises on a
write the case says must not happen, so a node that does it turns the case red.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from omnimarket.events.pr_landing.model_pr_landing_state import ModelPrLandingState
from omnimarket.handlers.chain_scenarios.doubles import BindingContext
from tests.unit.nodes.node_pr_landing_orchestrator._builders import passing_gate_facts

_NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

# ---- goal verification orchestrator


def _goal(number: int) -> UUID:
    return UUID(f"00000000-0000-4000-9000-{number:012d}")


def _revision(number: int) -> UUID:
    return UUID(f"00000000-0000-4000-9100-{number:012d}")


def goal_engine(_ctx: BindingContext) -> Any:
    from omnibase_core.enums.ticket.enum_dod_check_type import EnumDodCheckType
    from omnibase_core.models.contracts.ticket.model_dod_evidence_check import (
        ModelDodEvidenceCheck,
    )
    from omnibase_core.models.ticket.model_contract_dod_item import (
        ModelContractDodItem,
    )

    from omnimarket.nodes.node_goal_verification_orchestrator.handlers import (
        handler_goal_verification as handler,
    )
    from omnimarket.nodes.node_goal_verification_orchestrator.handlers.store_goal_verification_inmemory import (
        StoreGoalVerificationInMemory,
    )
    from omnimarket.nodes.node_goal_verification_orchestrator.models import (
        model_goal_verification as models,
    )

    store = StoreGoalVerificationInMemory()

    def preload(number: int, attempts: int, age_s: int, exhausted: bool) -> None:
        at = _NOW - timedelta(seconds=age_s)
        goal, revision = _goal(number), _revision(number)
        store.record_close(
            models.ModelGoalClosure(
                goal_id=goal,
                contract_revision=revision,
                closing_event_id=UUID(int=900 + number),
                source=models.EnumGoalClosureSource.RESULT,
                observed_at=at,
            )
        )
        for _ in range(attempts):
            store.mark_attempt(goal, revision, at)
        if exhausted:
            store.mark_exhausted(goal, revision, "verifier_attempts_exhausted")

    preload(2, 1, 60, False)
    preload(6, 3, 5000, True)
    preload(7, 1, 1000, False)
    preload(8, 3, 1000, False)

    writes: list[tuple[str, str]] = []
    engine_box: list[Any] = []

    def record(target: str, goal: object) -> None:
        if not engine_box[0].skip_writes:
            writes.append((target, str(goal)))

    def recording(inner: Callable[..., Any], target: str) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            result = inner(*args, **kwargs)
            record(target, getattr(args[0], "goal_id", args[0]))
            return result

        return call

    for method, target in (
        ("record_close", "close_recorded"),
        ("mark_attempt", "attempt"),
        ("record_disposition", "disposition_recorded"),
        ("mark_verdict", "verdict_recorded"),
        ("mark_exhausted", "exhausted"),
    ):
        setattr(store, method, recording(getattr(store, method), target))

    class Reader:
        def read(self, goal_id: UUID, contract_revision: UUID) -> Any:
            if goal_id == _goal(3):
                return None
            check = ModelDodEvidenceCheck(
                check_type=EnumDodCheckType.DISPOSITION, check_value="lane-verdict"
            )
            return models.ModelGoalContractRevision(
                goal_id=goal_id,
                revision_id=contract_revision,
                ticket_id="OMN-20033",
                level="workflow_lane",
                contract_schema_version="1.0.0",
                dod_evidence=(
                    ModelContractDodItem(
                        id="goal-disposition",
                        description="Calling lane records its disposition",
                        checks=[check],
                    ),
                ),
            )

        def find_by_delegation_correlation(self, _correlation: object) -> None:
            return None

    class Publisher:
        def publish(self, command: Any) -> None:
            if command.goal_id not in (_goal(1), _goal(7)):
                raise RuntimeError(f"tripwire: run started for {command.goal_id}")
            record("verifier_start", command.goal_id)

    engine: Any = handler.HandlerGoalVerification(
        store=store,
        contract_reader=Reader(),
        publisher=Publisher(),
        clock=lambda: _NOW,
    )
    engine.writes, engine.skip_writes, engine.calls = writes, False, 0
    engine_box.append(engine)
    return engine


# ---- pr landing orchestrator


def plo_store(_ctx: BindingContext) -> Any:
    """A row store that holds PR 7004 in CHECKS_PENDING."""
    from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
        ModelPrLandingWorkflowRow,
    )
    from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
        InMemoryPrLandingRowStore,
        encode_row,
    )

    repository = "OmniNode-ai/omnimarket"
    entered = _NOW - timedelta(minutes=5)
    landing = ModelPrLandingState(
        repository=repository,
        pr_number=7004,
        state="CHECKS_PENDING",
        head_sha="4" * 40,
        base_ref="dev",
        ticket_ids=("OMN-20866",),
        source_seq=1,
        seq=3,
        entered_state_at=entered,
    )
    row = ModelPrLandingWorkflowRow(
        repository=repository,
        pr_number=7004,
        landing_key=f"{repository}#7004",
        landing=landing,
        reads_issued=1,
        reads_answered=1,
        updated_at=entered,
    )
    store = InMemoryPrLandingRowStore()
    store._rows[f"{repository}#7004"] = (encode_row(row), 1)
    return store


def plo_gate(_ctx: BindingContext) -> Any:
    return passing_gate_facts()
