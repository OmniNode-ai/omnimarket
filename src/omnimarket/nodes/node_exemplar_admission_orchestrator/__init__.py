# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""TC.5 exemplar admission orchestrator (OMN-21128)."""

from omnimarket.nodes.node_exemplar_admission_orchestrator.handlers.handler_exemplar_admission_orchestrator import (
    HandlerExemplarAdmissionOrchestrator,
)


class NodeExemplarAdmissionOrchestrator(HandlerExemplarAdmissionOrchestrator):
    """ONEX entrypoint for the stateless admission coordinator."""


__all__ = ["HandlerExemplarAdmissionOrchestrator", "NodeExemplarAdmissionOrchestrator"]
