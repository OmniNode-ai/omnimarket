# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative effect node of the draft merge reading."""

from __future__ import annotations

from typing import TYPE_CHECKING

from omnibase_core.nodes.node_effect import NodeEffect

if TYPE_CHECKING:
    from omnibase_core.models.container.model_onex_container import ModelONEXContainer


class NodeDraftMergeReadingEffect(NodeEffect):
    """Effect node: HandlerDraftMergeReading reads local clones and writes nothing to them."""

    def __init__(self, container: ModelONEXContainer) -> None:
        super().__init__(container)
