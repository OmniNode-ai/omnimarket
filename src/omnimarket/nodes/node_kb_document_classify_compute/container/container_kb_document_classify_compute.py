# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler factory for node_kb_document_classify_compute."""

from __future__ import annotations

from omnimarket.nodes.node_kb_document_classify_compute.handlers.handler_kb_document_classify import (
    HandlerKbDocumentClassify,
)

__all__ = ["create_handler_kb_document_classify"]


def create_handler_kb_document_classify() -> HandlerKbDocumentClassify:
    """Build the handler with its default dependencies."""
    return HandlerKbDocumentClassify()
