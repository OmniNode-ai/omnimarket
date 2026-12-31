# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFrameLayout`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_layout import (
    HandlerNodeFrameLayout,
    LayoutRefusedError,
    check_text,
    dotted_module,
    import_text,
    module_text,
    render_documents,
)
from omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_layout import (
    ProtocolFrameLayout,
)

FRAME_LAYOUT: Final[ProtocolFrameLayout] = HandlerNodeFrameLayout()

__all__ = [
    "FRAME_LAYOUT",
    "LayoutRefusedError",
    "check_text",
    "dotted_module",
    "import_text",
    "module_text",
    "render_documents",
]
