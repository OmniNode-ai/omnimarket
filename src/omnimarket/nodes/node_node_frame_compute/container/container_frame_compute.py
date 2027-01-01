# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolFrameCompute`` in this process, and the name rules it shares."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_node_frame_compute.handlers.handler_node_frame_compute import (
    HandlerNodeFrameCompute,
    import_key,
    import_table,
    listed_import_text,
    natural_key,
    stem_text,
)
from omnimarket.nodes.node_node_frame_compute.protocols.protocol_frame_compute import (
    ProtocolFrameCompute,
)

FRAME_COMPUTE: Final[ProtocolFrameCompute] = HandlerNodeFrameCompute()

__all__ = [
    "FRAME_COMPUTE",
    "import_key",
    "import_table",
    "listed_import_text",
    "natural_key",
    "stem_text",
]
