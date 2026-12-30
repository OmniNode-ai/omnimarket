# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Intake and refusal models for the repo-health classify and repair lane.

Shared by the classify node, the repair node and the pr-lifecycle orchestrator.
The strict classification and failure envelope stay in ``omnimarket.events.repo_health``.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.events.repo_health import ModelRepoHealthFailureEnvelope


class EnumRepoHealthStage(StrEnum):
    """Stage of the repo-health lane that refused a command."""

    CLASSIFY = "classify"
    REPAIR = "repair"


class ModelRepoHealthRefusal(BaseModel):
    """Typed refusal published instead of a result when a command is incomplete.

    A command that omits required fields is refused with the names of the
    missing fields, so the producer reads what to supply; it is never a handler
    error. The same refusal shape serves classify and repair.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: Literal["refused"] = Field(
        default="refused",
        description="Always 'refused'; tells a refusal from a result.",
    )
    stage: EnumRepoHealthStage = Field(
        ..., description="Stage of the lane that refused the command."
    )
    correlation_id: UUID | None = Field(
        default=None,
        description="Correlation ID of the refused command, None when it carried none.",
    )
    missing_fields: tuple[str, ...] = Field(
        ..., description="Names of the required fields the command did not carry."
    )
    reason: str = Field(..., description="Human-readable statement of the refusal.")


class ModelRepoHealthFailureEvidence(BaseModel):
    """Failure evidence a triage producer may carry for the repo-health lane.

    Every field is optional: a producer that cannot name the failing command or
    branch leaves it unset, and the classify node refuses the command with the
    missing field names rather than classifying on a guess.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    branch: str | None = Field(
        default=None, description="Branch the failure was seen on."
    )
    failing_command: str | None = Field(
        default=None, description="Command whose non-zero exit produced the failure."
    )
    exit_code: int | None = Field(
        default=None, description="Exit code of the failing command."
    )
    failing_paths: tuple[str, ...] = Field(default_factory=tuple)
    pr_changed_paths: tuple[str, ...] = Field(default_factory=tuple)
    dev_baseline_paths: tuple[str, ...] = Field(default_factory=tuple)
    external_markers: tuple[str, ...] = Field(default_factory=tuple)


class ModelRepoHealthClassifyRequest(BaseModel):
    """Wire form of a classify command: every required field may be absent.

    The strict ``ModelRepoHealthFailureEnvelope`` rejects an incomplete command
    before the handler runs, which surfaces as a handler error. This request
    accepts the same fields as optional and unknown keys ignored, so the handler
    can answer an incomplete command with a ``ModelRepoHealthRefusal``.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: UUID | None = None
    repo: str | None = None
    pr_number: int | None = None
    branch: str | None = None
    failing_command: str | None = None
    exit_code: int | None = None
    failing_paths: tuple[str, ...] = ()
    pr_changed_paths: tuple[str, ...] = ()
    dev_baseline_paths: tuple[str, ...] = ()
    external_markers: tuple[str, ...] = ()

    def missing_fields(self) -> tuple[str, ...]:
        """Required envelope fields this request does not carry, in model order."""
        required = ("correlation_id", "repo", "branch", "failing_command", "exit_code")
        return tuple(name for name in required if getattr(self, name) is None)

    @classmethod
    def from_envelope(cls, envelope: ModelRepoHealthFailureEnvelope) -> Self:
        """Wrap a complete envelope as a request."""
        return cls.model_validate(envelope.model_dump())

    def to_envelope(self) -> ModelRepoHealthFailureEnvelope:
        """Return the strict envelope; call only when nothing is missing."""
        return ModelRepoHealthFailureEnvelope.model_validate(self.model_dump())


__all__ = [
    "EnumRepoHealthStage",
    "ModelRepoHealthClassifyRequest",
    "ModelRepoHealthFailureEvidence",
    "ModelRepoHealthRefusal",
]
