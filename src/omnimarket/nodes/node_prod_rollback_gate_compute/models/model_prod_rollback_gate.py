# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Wire types and the pure gate for a production ROLLBACK.

WHY THIS EXISTS
    The prod-promotion gate already computes a ``rollback_target`` on every
    branch, and the deploy carries it forward, and nothing in the node set could
    ever act on it: there was no rollback primitive anywhere. The corridor's
    fallback was a hand step under a second grant, which is the one step taken
    under incident pressure and the one with no machine checking it. This module
    is the decision half of that primitive -- given what prod is serving now, the
    target it would return to, and the second grant, it says whether the rollback
    may proceed and why not when it may not.

WHAT IT DELIBERATELY DOES NOT DO
    It performs no rollback. Pure compute: no I/O, no bus, no DB, no subprocess,
    no clock. The acting half is the deploy workflow's own job, exactly as the
    promotion gate decides and ``deploy-onex-prod.yml`` acts. A decision node
    that could also move prod would be a gate that can bypass itself.

THREE RULES HERE THAT ARE NOT THE PROMOTION GATE'S
    1. Dual control IS enforced. ``ModelProdPromotionGrant`` documents that
       dual control is deliberately off for PROMOTION (OMN-14814): with a single
       CODEOWNER, requiring ``approved_by != requested_by`` would have wedged
       prod permanently. That reason has expired -- there are three code owners
       on the production reviewer list now -- and it never applied to rollback
       anyway. A rollback is dispatched mid-incident, which is precisely when one
       person holding both halves is how an outage gets widened by the fix.
    2. Health is recorded, never gated on. A rollback is what you do BECAUSE
       prod is unhealthy. A gate that required healthy prod would refuse exactly
       the rollbacks that matter, and one that required UNHEALTHY would refuse a
       rollback from a deploy that is serving fine but wrong. The fact rides on
       the decision for audit and decides nothing.
    3. A deploy that never ran is not a rollback. Merged is merged and there is
       no un-merge, but nothing was promoted, so there is nothing to undo: that
       is an abort -- stop pushing, deploy nothing, unpark -- and an abort needs
       no grant. Asking for a rollback there is answered with the abort path,
       not with a refusal the caller has to interpret.
"""

# These types live in the node rather than in ``omnimarket.events`` beside
# ``runtime_deployment``: operator ruling 2026-10-01 (OMN-20304) refuses a new
# code file outside a canonical location, and the events package is not one.
# The sibling module there is grandfathered by the shrink-only baseline, not a
# pattern to copy. A second node needing these imports them from here.
from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.events.runtime_deployment import (
    EnumRuntimeLane,
    ModelProdHealthFact,
    ModelProdPromotionGrant,
)

__all__: list[str] = [
    "EnumProdRollbackOutcome",
    "ModelProdRollbackGateCommand",
    "ModelProdRollbackGateDecision",
    "evaluate_prod_rollback_gate",
]


class EnumProdRollbackOutcome(StrEnum):
    """One typed code per return point of the prod-rollback gate.

    Same discipline as :class:`EnumProdGateOutcome`: the branch identity is
    machine-readable, so a consumer never parses the English in ``reason`` to
    find out which refusal fired. Every member corresponds to exactly one return
    point below, and a branch added without one fails to construct.
    """

    #: Prod, every check satisfied: the rollback may be dispatched.
    ALLOWED = "allowed"
    #: Non-prod lane: rolling a lane back is ungated, like deploying to it.
    ALLOWED_LANE_NOT_GATED = "allowed_lane_not_gated"

    #: The promotion never reached prod, so there is nothing to undo. Not a
    #: refusal of the rollback so much as a redirection to the abort path.
    NOT_A_ROLLBACK_DEPLOY_NEVER_RAN = "not_a_rollback_deploy_never_ran"

    # -- target refusals: what we would roll back from, and to
    MISSING_SERVING_DIGEST = "missing_serving_digest"
    MISSING_ROLLBACK_TARGET = "missing_rollback_target"
    TARGET_EQUALS_SERVING = "target_equals_serving"
    SERVING_DIGEST_NOT_PINNED = "serving_digest_not_pinned"
    ROLLBACK_TARGET_NOT_PINNED = "rollback_target_not_pinned"

    # -- second-grant refusals
    MISSING_ROLLBACK_GRANT = "missing_rollback_grant"
    EXPIRED_ROLLBACK_GRANT = "expired_rollback_grant"
    CONSUMED_ROLLBACK_GRANT = "consumed_rollback_grant"
    GRANT_LANE_MISMATCH = "grant_lane_mismatch"
    GRANT_TARGET_MISMATCH = "grant_target_mismatch"
    GRANT_BATCH_MISMATCH = "grant_batch_mismatch"
    #: ``approved_by == requested_by``. Enforced here even though the promotion
    #: gate does not enforce it; see rule 1 in the module docstring.
    GRANT_SELF_DISPATCHED = "grant_self_dispatched"


class ModelProdRollbackGateCommand(BaseModel):
    """Deterministic facts for one prod-rollback decision.

    Every field is a resolved fact stamped by the orchestrator or a resolver
    effect, never an assertion the caller makes about itself. The two ``_pinned``
    booleans come from a registry read, ``prod_health`` from the live probe, and
    ``evaluated_at`` from the runtime -- the compute owns no clock, so a gate
    evaluated twice on the same facts returns the same decision forever.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    runtime_lane: EnumRuntimeLane = Field(
        ..., description="Lane being rolled back; only PROD is gated."
    )
    deploy_has_run: bool = Field(
        ...,
        description=(
            "Whether the promotion actually deployed. False means nothing was "
            "promoted, so the corridor's abort path applies and no grant is "
            "needed; see rule 3 in the module docstring."
        ),
    )
    serving_image_digest: str | None = Field(
        default=None,
        description=(
            "Digest prod is serving right now, read back from the runtime -- the "
            "image being rolled back FROM. Never the digest that was granted: a "
            "partially-applied promotion is exactly when those two differ."
        ),
    )
    rollback_target_digest: str | None = Field(
        default=None,
        description=(
            "Digest to return to, as carried on the promotion gate decision. The "
            "gate resolves it; this node checks it is usable."
        ),
    )
    serving_digest_pinned: bool = Field(
        default=False,
        description=(
            "Registry read: the serving digest still carries a pinned tag. False "
            "fails closed, because a rollback that cannot name where it came "
            "from cannot be audited or undone in turn."
        ),
    )
    rollback_target_pinned: bool = Field(
        default=False,
        description=(
            "Registry read: the rollback target still carries a pinned tag. False "
            "fails closed -- an unpinned target may have been garbage-collected, "
            "and discovering that mid-rollback turns one outage into two."
        ),
    )
    promotion_batch_id: str | None = Field(
        default=None,
        description="Promotion batch the rollback belongs to, matched against the grant.",
    )
    rollback_grant: ModelProdPromotionGrant | None = Field(
        default=None,
        description=(
            "The SECOND grant, signed before dispatch and read from main. Absent "
            "fails closed; it is never defaulted from the promotion's own grant, "
            "which authorized the opposite direction."
        ),
    )
    requested_by: str | None = Field(
        default=None,
        description="Identity dispatching the rollback; must differ from the approver.",
    )
    prod_health: ModelProdHealthFact | None = Field(
        default=None,
        description=(
            "Probed prod health. Recorded on the decision for audit and gated on "
            "by nothing; see rule 2 in the module docstring."
        ),
    )
    evaluated_at: datetime | None = Field(
        default=None,
        description=(
            "Deterministic evaluation stamp from the orchestrator/runtime. "
            "Required for the PROD branch: the compute never calls now()."
        ),
    )
    correlation_id: UUID | None = Field(
        default=None, description="Correlation id echoed onto the decision."
    )


class ModelProdRollbackGateDecision(BaseModel):
    """Whether this prod rollback may be dispatched, and on what grounds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allowed: bool = Field(..., description="True if the rollback may be dispatched.")
    rollback_target_digest: str | None = Field(
        default=None,
        description=(
            "The digest to deploy, set only when allowed. None on every refusal, "
            "so a consumer that ignores `allowed` still cannot act on a refusal."
        ),
    )
    reason: str = Field(
        ..., min_length=1, description="Human-readable reason for this decision."
    )
    outcome: EnumProdRollbackOutcome = Field(
        ..., description="Typed code for the branch that produced this decision."
    )

    # -- echoes, for the audit row a refusal would otherwise have no way to write
    serving_image_digest: str | None = Field(
        default=None, description="What prod was serving when the gate evaluated."
    )
    grant_id: str | None = Field(
        default=None, description="Grant the decision was taken under, when present."
    )
    prod_health: ModelProdHealthFact | None = Field(
        default=None, description="Probed health at evaluation time; audit only."
    )
    evaluated_at: datetime | None = Field(
        default=None, description="When the gate evaluated."
    )
    correlation_id: UUID | None = Field(
        default=None, description="Correlation id of the run that asked."
    )


def _refuse(
    outcome: EnumProdRollbackOutcome,
    reason: str,
    command: ModelProdRollbackGateCommand,
) -> ModelProdRollbackGateDecision:
    """Build a refusal that carries no usable target.

    Centralized so every refusal is identical in shape: ``allowed=False`` and
    ``rollback_target_digest=None`` together, never one without the other.
    """
    return ModelProdRollbackGateDecision(
        allowed=False,
        rollback_target_digest=None,
        reason=f"{outcome.value}: {reason}",
        outcome=outcome,
        serving_image_digest=command.serving_image_digest,
        grant_id=(
            None if command.rollback_grant is None else command.rollback_grant.grant_id
        ),
        prod_health=command.prod_health,
        evaluated_at=command.evaluated_at,
        correlation_id=command.correlation_id,
    )


def evaluate_prod_rollback_gate(
    command: ModelProdRollbackGateCommand,
) -> ModelProdRollbackGateDecision:
    """Decide whether one prod rollback may be dispatched.

    Pure and total: every path returns a decision, and the only raise is the
    missing deterministic stamp, which is a programming error in the caller
    rather than a refusal of the request.

    Order matters. The cheap structural facts are checked before the grant, so a
    rollback with no target refuses on the target rather than on a grant that
    could never have matched it, and an operator reading the outcome is pointed
    at the thing they have to fix.
    """
    if command.runtime_lane is not EnumRuntimeLane.PROD:
        return ModelProdRollbackGateDecision(
            allowed=True,
            rollback_target_digest=command.rollback_target_digest,
            reason=(
                f"{command.runtime_lane.value} lane is not gated; rollback may proceed"
            ),
            outcome=EnumProdRollbackOutcome.ALLOWED_LANE_NOT_GATED,
            serving_image_digest=command.serving_image_digest,
            grant_id=(
                None
                if command.rollback_grant is None
                else command.rollback_grant.grant_id
            ),
            prod_health=command.prod_health,
            evaluated_at=command.evaluated_at,
            correlation_id=command.correlation_id,
        )

    if command.evaluated_at is None:
        raise ValueError(
            "prod rollback gate requires a deterministic evaluated_at stamped by "
            "the orchestrator/runtime; the compute never calls datetime.now()"
        )

    # Rule 3: nothing was promoted, so there is nothing to undo.
    if not command.deploy_has_run:
        return _refuse(
            EnumProdRollbackOutcome.NOT_A_ROLLBACK_DEPLOY_NEVER_RAN,
            (
                "the promotion never deployed, so prod is already on the image "
                "this would roll back to; use the corridor's abort path (stop "
                "pushing, deploy nothing, unpark) which needs no grant"
            ),
            command,
        )

    serving = (command.serving_image_digest or "").strip()
    target = (command.rollback_target_digest or "").strip()

    if not serving:
        return _refuse(
            EnumProdRollbackOutcome.MISSING_SERVING_DIGEST,
            (
                "no digest was read back from the prod runtime, so the gate "
                "cannot tell what it would be rolling back from"
            ),
            command,
        )
    if not target:
        return _refuse(
            EnumProdRollbackOutcome.MISSING_ROLLBACK_TARGET,
            "the promotion carried no rollback target to return to",
            command,
        )
    if target == serving:
        return _refuse(
            EnumProdRollbackOutcome.TARGET_EQUALS_SERVING,
            (
                f"the rollback target {target} is already what prod is serving; "
                "dispatching this would report a successful rollback having "
                "changed nothing"
            ),
            command,
        )
    if not command.serving_digest_pinned:
        return _refuse(
            EnumProdRollbackOutcome.SERVING_DIGEST_NOT_PINNED,
            (
                f"the serving digest {serving} carries no pinned registry tag, so "
                "this rollback could not itself be rolled back"
            ),
            command,
        )
    if not command.rollback_target_pinned:
        return _refuse(
            EnumProdRollbackOutcome.ROLLBACK_TARGET_NOT_PINNED,
            (
                f"the rollback target {target} carries no pinned registry tag and "
                "may already have been collected"
            ),
            command,
        )

    grant = command.rollback_grant
    if grant is None:
        return _refuse(
            EnumProdRollbackOutcome.MISSING_ROLLBACK_GRANT,
            (
                "a prod rollback requires its own grant, signed before dispatch "
                "and read from main; the promotion's grant authorized the other "
                "direction and is not reused"
            ),
            command,
        )
    if grant.consumed_at is not None:
        return _refuse(
            EnumProdRollbackOutcome.CONSUMED_ROLLBACK_GRANT,
            (
                f"grant {grant.grant_id} was already consumed at "
                f"{grant.consumed_at.isoformat()}; grants are single-use"
            ),
            command,
        )
    if grant.expires_at <= command.evaluated_at:
        return _refuse(
            EnumProdRollbackOutcome.EXPIRED_ROLLBACK_GRANT,
            (
                f"grant {grant.grant_id} expired at "
                f"{grant.expires_at.isoformat()}, before the gate evaluated at "
                f"{command.evaluated_at.isoformat()}"
            ),
            command,
        )
    if grant.approved_lane is not EnumRuntimeLane.PROD:
        return _refuse(
            EnumProdRollbackOutcome.GRANT_LANE_MISMATCH,
            (
                f"grant {grant.grant_id} authorizes the "
                f"{grant.approved_lane.value} lane, not prod"
            ),
            command,
        )
    # The grant authorizes the digest being DEPLOYED, which on a rollback is the
    # target. A grant naming the serving digest authorizes the promotion that is
    # being undone, and accepting it here would let the outgoing promotion's own
    # paperwork authorize its reversal.
    if grant.approved_image_digest.strip() != target:
        return _refuse(
            EnumProdRollbackOutcome.GRANT_TARGET_MISMATCH,
            (
                f"grant {grant.grant_id} authorizes "
                f"{grant.approved_image_digest}, which is not the rollback target "
                f"{target}"
            ),
            command,
        )
    if (
        command.promotion_batch_id is not None
        and grant.approved_promotion_batch_id != command.promotion_batch_id
    ):
        return _refuse(
            EnumProdRollbackOutcome.GRANT_BATCH_MISMATCH,
            (
                f"grant {grant.grant_id} authorizes batch "
                f"{grant.approved_promotion_batch_id}, not "
                f"{command.promotion_batch_id}"
            ),
            command,
        )
    # Rule 1: dual control, enforced here and not on promotion.
    requester = (command.requested_by or "").strip()
    if not requester:
        return _refuse(
            EnumProdRollbackOutcome.GRANT_SELF_DISPATCHED,
            (
                "no dispatcher identity was supplied, so the gate cannot show the "
                "approver and the dispatcher are two people"
            ),
            command,
        )
    if requester.casefold() == grant.approved_by.strip().casefold():
        return _refuse(
            EnumProdRollbackOutcome.GRANT_SELF_DISPATCHED,
            (
                f"{requester} both signed grant {grant.grant_id} and is "
                "dispatching it; a rollback needs two people"
            ),
            command,
        )

    return ModelProdRollbackGateDecision(
        allowed=True,
        rollback_target_digest=target,
        reason=(
            f"rollback authorized: prod is serving {serving}, returning to "
            f"{target} under grant {grant.grant_id} approved by "
            f"{grant.approved_by} and dispatched by {requester}; both digests "
            "carry pinned registry tags"
        ),
        outcome=EnumProdRollbackOutcome.ALLOWED,
        serving_image_digest=serving,
        grant_id=grant.grant_id,
        prod_health=command.prod_health,
        evaluated_at=command.evaluated_at,
        correlation_id=command.correlation_id,
    )
