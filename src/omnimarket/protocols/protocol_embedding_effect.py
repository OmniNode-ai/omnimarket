# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Protocol for embedding effects."""

from __future__ import annotations

from typing import Protocol

from omnibase_infra.nodes.node_llm_embedding_effect import (
    ModelLlmEmbeddingRequest,
    ModelLlmEmbeddingResponse,
)


class ProtocolEmbeddingEffect(Protocol):
    """Embedding effect boundary."""

    async def execute(
        self, request: ModelLlmEmbeddingRequest
    ) -> ModelLlmEmbeddingResponse: ...


__all__ = ["ProtocolEmbeddingEffect"]
