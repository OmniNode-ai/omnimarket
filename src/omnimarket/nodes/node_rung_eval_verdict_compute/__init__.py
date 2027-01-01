# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Exit verdict of the nightly rung eval (OMN-28910)."""

from omnimarket.nodes.node_rung_eval_verdict_compute.handlers.handler_rung_eval_verdict import (
    HandlerRungEvalVerdict,
)


class NodeRungEvalVerdictCompute(HandlerRungEvalVerdict):
    """ONEX entrypoint for the nightly rung eval's exit verdict."""


__all__ = ["HandlerRungEvalVerdict", "NodeRungEvalVerdictCompute"]
