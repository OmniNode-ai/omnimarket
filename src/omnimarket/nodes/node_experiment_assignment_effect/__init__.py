# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_experiment_assignment_effect: which variant of a stored experiment a subject gets (OMN-28968)."""

from omnimarket.nodes.node_experiment_assignment_effect.handlers.handler_experiment_assignment import (
    HandlerExperimentAssignment,
)

__all__ = ["HandlerExperimentAssignment", "NodeExperimentAssignmentEffect"]


class NodeExperimentAssignmentEffect(HandlerExperimentAssignment):
    """ONEX entry-point wrapper for HandlerExperimentAssignment."""
