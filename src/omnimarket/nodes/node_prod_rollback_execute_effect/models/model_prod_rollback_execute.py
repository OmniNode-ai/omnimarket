# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and outcome of carrying out one decided production rollback (OMN-28792).

The executor is the acting half of OMN-28791. It takes a decision the gate already
made and pins production to that decision's target digest. It NEVER re-decides: the
request carries the whole ``ModelProdRollbackGateDecision``, and the only two things
the executor reads from it are ``allowed`` and ``rollback_target_digest``. Re-deriving
the verdict here is precisely how two halves of one rule drift apart, so the grant,
the probed health and the pinning facts are deliberately not consulted again, even
though they are right there on the decision (AC4).
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_prod_rollback_gate_compute.models.model_prod_rollback_gate import (
    ModelProdRollbackGateDecision,
)

__all__: list[str] = [
    "EnumProdRollbackExecuteOutcome",
    "ModelProdRollbackExecuteRequest",
    "ModelProdRollbackExecuteResult",
]


class EnumProdRollbackExecuteOutcome(StrEnum):
    """What the executor did, one member per terminal state."""

    ROLLED_BACK = "rolled_back"
    """Prod was pinned to the target and read back serving exactly it."""

    REFUSED_DECISION_NOT_ALLOWED = "refused_decision_not_allowed"
    """``allowed`` was false. No cluster write was attempted."""

    REFUSED_NO_ROLLBACK_TARGET = "refused_no_rollback_target"
    """``rollback_target_digest`` was absent. No cluster write was attempted."""

    PIN_REFUSED = "pin_refused"
    """The pin was attempted and the cluster did not accept it."""

    READBACK_DIGEST_MISMATCH = "readback_digest_mismatch"
    """The pin was accepted and prod came back serving a different digest."""

    READBACK_UNAVAILABLE = "readback_unavailable"
    """The serving digest could not be read after the pin. Fails closed: unknown is never success."""


class ModelProdRollbackExecuteRequest(BaseModel):
    """One decided rollback, handed to the executor for action."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: ModelProdRollbackGateDecision = Field(
        description="The gate's decision, carried whole and never re-evaluated."
    )
    initiated_by: str = Field(
        min_length=1,
        description="Attribution recorded on the cluster write, for the audit trail.",
    )


class ModelProdRollbackExecuteResult(BaseModel):
    """What the executor did, and what prod is serving afterwards."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    rolled_back: bool = Field(
        description="True only on a verified readback of the target."
    )
    outcome: EnumProdRollbackExecuteOutcome = Field(description="The terminal state.")
    reason: str = Field(min_length=1, description="One line a person can act on.")
    target_digest: str | None = Field(
        default=None, description="The digest the executor was asked to pin."
    )
    serving_digest: str | None = Field(
        default=None, description="What prod served on readback, when it could be read."
    )
    pin_attempted: bool = Field(
        default=False,
        description="Whether any cluster write was attempted. False on every refusal.",
    )
