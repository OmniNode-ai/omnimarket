# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolDeclarationLine`` in this process, and the words it is asked with."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.model_declaration_line import ModelDeclarationMarkers
from omnimarket.nodes.node_lane_declaration_line_compute.handlers.handler_lane_declaration_line_compute import (
    HandlerLaneDeclarationLineCompute,
)
from omnimarket.protocols.protocol_declaration_line import ProtocolDeclarationLine

DECLARATION_LINE: Final[ProtocolDeclarationLine] = HandlerLaneDeclarationLineCompute()
DECLARATION_MARKERS: Final[tuple[str, ...]] = ModelDeclarationMarkers.model_validate(
    load_packaged_contract_section("node_remote_lane_close_compute", "config")
).declaration_markers
