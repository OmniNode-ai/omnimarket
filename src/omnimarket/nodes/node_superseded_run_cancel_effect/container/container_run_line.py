# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ProtocolRunLineDecide in this process (OMN-28167)."""

from __future__ import annotations

from typing import Final

from omnimarket.nodes.node_superseded_run_cancel_effect.handlers.handler_run_line_decide import (
    HandlerRunLineDecide,
)
from omnimarket.nodes.node_superseded_run_cancel_effect.protocols.protocol_run_line_decide import (
    ProtocolRunLineDecide,
)

RUN_LINE: Final[ProtocolRunLineDecide] = HandlerRunLineDecide()

__all__ = ["RUN_LINE"]
