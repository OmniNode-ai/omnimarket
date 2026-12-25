"""ModelDodVerifyCompletedEvent — emitted when DoD verification finishes."""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.enums.enum_dod_acceptance_basis import EnumDodAcceptanceBasis
from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.models.model_criteria_drift import (
    ModelCriteriaAmendment,
    ModelCriterionDrift,
)
from omnimarket.models.model_dod_criterion_result import ModelDodCriterionResult
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.models.model_local_done_gate_receipt import ModelLocalDoneGateReceipt


class ModelDodVerifyCompletedEvent(BaseModel):
    """Final event when DoD verification finishes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(...)
    ticket_id: str = Field(...)
    status: EnumDodVerifyStatus = Field(...)
    # OMN-19514: the delegation run this verification judged; see the state.
    delegation_correlation_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    goal_id: UUID | None = Field(default=None, exclude_if=lambda value: value is None)
    parent_goal_id: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    level: Literal["delegate_call", "workflow_lane", "interactive_session"] | None = (
        Field(default=None, exclude_if=lambda value: value is None)
    )
    contract_revision: UUID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # OMN-20696: the contract the verdict was evaluated against. Omitted
    # when unset so older consumers see the shape they saw before.
    contract_source: EnumDodContractSource | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    contract_repository: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    contract_commit_sha: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    merged_pr_number: int | None = Field(
        default=None,
        strict=True,
        gt=0,
        exclude_if=lambda value: value is None,
        description="PR of a verified merge event bound to this product repository and revision.",
    )
    contract_repo_path: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    started_at: datetime = Field(...)
    completed_at: datetime = Field(...)
    checks: list[ModelEvidenceCheckResult] = Field(default_factory=list)
    total_checks: int = Field(default=0, ge=0)
    verified_count: int = Field(default=0, ge=0)
    failed_count: int = Field(default=0, ge=0)
    skipped_count: int = Field(default=0, ge=0)
    superseded_count: int = Field(default=0, ge=0)
    # OMN-25856: set only when the dispatch budget stopped the run — how many
    # checks ran and how many did not. See ModelDodVerifyState.
    budget_checks_run: int | None = Field(
        default=None, ge=0, exclude_if=lambda value: value is None
    )
    budget_checks_not_run: int | None = Field(
        default=None, ge=0, exclude_if=lambda value: value is None
    )
    # OMN-15391: executed, exited 0, but exit-status-invariant over the product
    # change. Provenance, never completion — see ModelDodVerifyState.
    non_probative_count: int = Field(default=0, ge=0)
    # OMN-15911: verdict-bearing checks that PASSED *and* executed the claimed
    # behavior. Carried on the terminal event so a bus consumer sees the same
    # discrimination the state does, without re-deriving it from `checks`.
    behavior_proving_count: int = Field(default=0, ge=0)
    # OMN-18135 AC4: carried on the event as well, so a bus consumer sees
    # the same split the receipt does rather than having to re-derive it.
    readback_proving_count: int = Field(default=0, ge=0)
    # OMN-17323: verifier-derived ``::pr-live-state`` overlays with no binding,
    # excluded from ``total_checks``. Carried on the terminal event for the same
    # reason ``superseded_count`` is — so a bus consumer can see the exclusion
    # in the denominator instead of inferring it from a counter mismatch.
    unbindable_overlay_count: int = Field(default=0, ge=0)
    # OMN-20153: what the acceptance evidence was written from, carried on the
    # terminal event so a bus consumer can split verdicts by it. Mirrors
    # ModelDodVerifyState; None means no ticket contract was loaded.
    acceptance_basis: EnumDodAcceptanceBasis | None = Field(default=None)
    acceptance_declared_falsifier_count: int = Field(default=0, ge=0)
    acceptance_runnable_falsifier_count: int = Field(default=0, ge=0)
    acceptance_unrunnable_labels: tuple[str, ...] = Field(default=())
    # OMN-19998: the runtime publishes the state this handler returns on the
    # terminal topic, so every field the state carries is a field of the event;
    # the five below were the ones missing, and the consumers refused each
    # published state as an extra input. Omitted when unset so older consumers
    # see the shape they saw before.
    dry_run: bool = Field(default=False, exclude_if=lambda value: not value)
    acceptance_self_accepted_bindings: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    acceptance_retired_bindings: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    acceptance_refused_retirements: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    acceptance_unbound_criteria: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    # OMN-28271: one result per declared criterion; omitted when none is named.
    criterion_results: tuple[ModelDodCriterionResult, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    # OMN-20858: see the state.
    criteria_revision: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    criteria_drift: tuple[ModelCriterionDrift, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    criteria_amendment: ModelCriteriaAmendment | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # OMN-26725: see the state.
    local_done_gate_receipt: ModelLocalDoneGateReceipt | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # OMN-26725: a local_done_gate run over a ticket with several governing
    # contracts has no single revision, so it carries one receipt per contract.
    local_done_gate_receipts: tuple[ModelLocalDoneGateReceipt, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    # OMN-21676: see the state.
    criteria_delegated: bool = Field(default=False, exclude_if=lambda value: not value)
    error_message: str | None = Field(default=None)
    # OMN-17022: carried on the terminal event so a bus consumer branches on
    # the typed cause instead of re-parsing ``error_message``. Set exactly
    # when ``status`` is UNRESOLVED, mirroring ModelDodVerifyState.
    unresolved_cause: EnumDodVerifyUnresolvedCause | None = Field(default=None)

    @model_validator(mode="after")
    def _cause_pairs_with_unresolved(self) -> Self:
        unresolved = self.status is EnumDodVerifyStatus.UNRESOLVED
        if unresolved != (self.unresolved_cause is not None):
            raise ValueError(
                "unresolved_cause is set exactly when status is UNRESOLVED; "
                f"got status={self.status.value}, "
                f"unresolved_cause={self.unresolved_cause!r} for {self.ticket_id}"
            )
        return self


__all__: list[str] = ["ModelDodVerifyCompletedEvent"]
