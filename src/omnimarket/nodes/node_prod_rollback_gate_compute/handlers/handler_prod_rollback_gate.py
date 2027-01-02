# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure prod-rollback-gate COMPUTE handler.

The decision half of the rollback primitive the node set never had. The
promotion gate computes a ``rollback_target`` on every branch and the deploy
carries it forward; until this node there was nothing that could decide whether
that target may actually be dispatched, so the corridor's rollback was a hand
step under a second grant with no machine checking it.

Pure: no I/O, no bus, no DB, no subprocess, no clock. It decides; the deploy
workflow acts, exactly as the promotion gate decides and ``deploy-onex-prod.yml``
acts. A node that could both authorize and perform a prod rollback would be a
gate able to bypass itself.

The rules, and why each one is where it is, are in the module docstring of
``.models.model_prod_rollback_gate``, which owns this node's types and the gate
function. Three are worth naming here because they differ from promotion:
dual control is enforced, probed health decides nothing, and a promotion that
never deployed is redirected to the corridor's abort path instead of refused.

Dispatch (canonical definition B, OMN-14355):
  The handler core is ``handle(request: ModelProdRollbackGateCommand) ->
  ModelProdRollbackGateDecision`` -- a single typed-payload positional returning
  the decision directly. The event-envelope boundary (dict/envelope coercion,
  handler-output wrapping, correlation-id propagation, the runtime-synthesized
  terminal event) is owned by the shared runtime adapter
  (``omnibase_core.runtime.runtime_local_adapter``), NOT this per-node core. The
  core imports no envelope type and no handler-output wrapper (C-core).
"""

from __future__ import annotations

from omnibase_core.enums.enum_runtime_lane import EnumRuntimeLane

from omnimarket.nodes.node_prod_rollback_gate_compute.models.model_prod_rollback_gate import (
    EnumProdRollbackOutcome,
    ModelProdRollbackGateCommand,
    ModelProdRollbackGateDecision,
)

HANDLER_ID = "prod-rollback-gate-compute"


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


def evaluate_gate(
    command: ModelProdRollbackGateCommand,
) -> ModelProdRollbackGateDecision:
    """Decide whether one prod rollback may be dispatched.

    The public, directly-testable surface, kept as a module function for the same
    reason the promotion gate does: the decision is worth exercising without
    standing up a handler, and every echo onto the decision happens inside the
    single gate function rather than per-branch at a call site.
    """
    return evaluate_prod_rollback_gate(command)


class HandlerProdRollbackGate:
    """Canonical COMPUTE handler: prod rollback facts -> gate decision."""

    async def handle(
        self, request: ModelProdRollbackGateCommand
    ) -> ModelProdRollbackGateDecision:
        """def-B compute: evaluate the rollback gate for the typed request.

        Pure and stateless. The shared runtime adapter resolves the contract
        ``input_model`` from the envelope/dict payload and passes the concrete
        ``ModelProdRollbackGateCommand`` positionally; this core returns the
        ``ModelProdRollbackGateDecision`` directly (no envelope wrapper, no
        handler-output wrapper).
        """
        return evaluate_gate(request)


__all__: list[str] = ["HANDLER_ID", "HandlerProdRollbackGate", "evaluate_gate"]
