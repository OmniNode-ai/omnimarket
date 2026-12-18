# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The registered route resolves to the plain typed handler and its request model."""

from importlib import import_module

import pytest

from omnimarket.adapters.codex.local_runtime_dispatch import _resolve_node_route
from omnimarket.nodes.node_kb_document_classify_compute.handlers.handler_kb_document_classify import (
    HandlerKbDocumentClassify,
)
from omnimarket.nodes.node_kb_document_classify_compute.models import (
    ModelKbDocumentClassifyRequest,
)

pytestmark = pytest.mark.unit


def test_registered_route() -> None:
    route = _resolve_node_route("node_kb_document_classify_compute")
    assert (
        route.command_topic == "onex.cmd.omnimarket.kb-document-classify-requested.v1"
    )
    assert route.terminal_topic == "onex.evt.omnimarket.kb-document-classified.v1"
    assert (
        getattr(import_module(route.handler_module), route.handler_class)
        is HandlerKbDocumentClassify
    )
    assert (
        getattr(import_module(route.input_model_module), route.input_model_name)
        is ModelKbDocumentClassifyRequest
    )
