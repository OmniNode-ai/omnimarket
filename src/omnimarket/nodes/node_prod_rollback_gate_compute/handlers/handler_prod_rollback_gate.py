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
``omnimarket.events.runtime_rollback``, which owns the shared types and the gate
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

from omnimarket.events.runtime_rollback import (
    ModelProdRollbackGateDecision,
    evaluate_prod_rollback_gate,
)
from omnimarket.nodes.node_prod_rollback_gate_compute.models.model_prod_rollback_gate_command import (
    ModelProdRollbackGateCommand,
)

HANDLER_ID = "prod-rollback-gate-compute"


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
