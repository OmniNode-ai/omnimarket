# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative compute node for knowledge base document classification; the contract routes to the handler."""

from __future__ import annotations

from omnibase_core.nodes.node_compute import NodeCompute

from omnimarket.nodes.node_kb_document_classify_compute.models import (
    ModelKbDocumentClassifyRequest,
    ModelKbDocumentClassifyResult,
)


class NodeKbDocumentClassifyCompute(
    NodeCompute[ModelKbDocumentClassifyRequest, ModelKbDocumentClassifyResult]
):
    """Thin shell: HandlerKbDocumentClassify, bound in contract.yaml, owns the logic."""


__all__ = ["NodeKbDocumentClassifyCompute"]
