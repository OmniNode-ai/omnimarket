# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for node_review_prompt_builder_compute (OMN-13210 / B1).

COMPUTE node. Pure transformation: builds the adversarial-review (system, user)
prompt pair from a template + context + target context-window via the
A1-rehomed ``omnimarket.review.prompt_builder.build_prompt`` primitive. No I/O.
"""

from __future__ import annotations

from omnimarket.nodes.node_review_prompt_builder_compute.models.model_review_prompt_builder import (
    ModelReviewPromptBuilderRequest,
)
from omnimarket.review.prompt_builder import (
    ModelPromptBuilderInput,
    ModelPromptBuilderOutput,
    build_prompt,
)


class HandlerPromptBuilderCompute:
    """COMPUTE: build the (system, user) prompt pair for one review route."""

    def handle(
        self, payload: ModelReviewPromptBuilderRequest
    ) -> ModelPromptBuilderOutput:
        """Build the prompt pair. Pure; returns the result, emits nothing."""
        return build_prompt(
            ModelPromptBuilderInput(
                prompt_template_id=payload.prompt_template_id,
                context_content=payload.context_content,
                model_context_window=payload.model_context_window,
                persona_markdown=payload.persona_markdown,
            )
        )


__all__: list[str] = ["HandlerPromptBuilderCompute"]
