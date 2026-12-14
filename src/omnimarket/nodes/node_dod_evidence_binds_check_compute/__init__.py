# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_dod_evidence_binds_check_compute — a new or changed dod_evidence item must bind a listed criterion."""

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)


class NodeDodEvidenceBindsCheckCompute(HandlerDodEvidenceBindsCheck):
    """ONEX entry-point wrapper for HandlerDodEvidenceBindsCheck."""


__all__ = ["HandlerDodEvidenceBindsCheck", "NodeDodEvidenceBindsCheckCompute"]
