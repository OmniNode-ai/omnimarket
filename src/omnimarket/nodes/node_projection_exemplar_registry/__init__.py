# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""TC.5 exemplar registry projection (OMN-21128)."""

from omnimarket.nodes.node_projection_exemplar_registry.handlers.handler_exemplar_registry_writer import (
    HandlerExemplarRegistryWriter,
)


class NodeProjectionExemplarRegistry(HandlerExemplarRegistryWriter):
    """ONEX entrypoint for the exemplar registry writer."""


__all__ = ["HandlerExemplarRegistryWriter", "NodeProjectionExemplarRegistry"]
