# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for node_review_prompt_builder_compute (OMN-13210 / B1).

COMPUTE node. Pure transformation: builds the adversarial-review (system, user)
prompt pair from a template + context + target context-window via the
A1-rehomed ``omnimarket.review.prompt_builder.build_prompt`` primitive. No I/O.
"""

from __future__ import annotations

from importlib.resources import files
from uuid import uuid4

import yaml
from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.nodes.node_review_prompt_builder_compute.handlers.changed_name_callers import (
    callers_section,
)
from omnimarket.nodes.node_review_prompt_builder_compute.models.model_caller_listing_limits import (
    ModelCallerListingLimits,
)
from omnimarket.nodes.node_review_prompt_builder_compute.models.model_review_prompt_builder import (
    ModelReviewPromptBuilderRequest,
)
from omnimarket.review.prompt_builder import (
    ModelPromptBuilderInput,
    ModelPromptBuilderOutput,
    build_prompt,
)

_HANDLER_ID = "node_review_prompt_builder_compute"
# Only this template reviews a diff, so only it has changed names to look up.
_DIFF_TEMPLATE_ID = "adversarial_reviewer_pr"


def caller_listing_limits() -> ModelCallerListingLimits:
    """The list limits, from the ``config.caller_listing`` block of the contract."""
    contract = files(f"omnimarket.nodes.{_HANDLER_ID}") / "contract.yaml"
    document = yaml.safe_load(contract.read_text(encoding="utf-8"))
    return ModelCallerListingLimits.model_validate(document["config"]["caller_listing"])


class HandlerPromptBuilderCompute:
    """COMPUTE: build the (system, user) prompt pair for one review route."""

    async def handle(
        self, request: ModelReviewPromptBuilderRequest
    ) -> ModelHandlerOutput[ModelPromptBuilderOutput]:
        """Build the prompt pair. Pure; returns the result, emits nothing."""
        section = None
        if request.prompt_template_id == _DIFF_TEMPLATE_ID:
            section = callers_section(
                request.context_content,
                request.changed_name_reading,
                caller_listing_limits(),
            )
        output = build_prompt(
            ModelPromptBuilderInput(
                prompt_template_id=request.prompt_template_id,
                context_content=request.context_content,
                model_context_window=request.model_context_window,
                persona_markdown=request.persona_markdown,
                callers_section=section,
            )
        )
        return ModelHandlerOutput.for_compute(
            input_envelope_id=uuid4(),
            correlation_id=request.correlation_id,
            handler_id=_HANDLER_ID,
            result=output,
        )


__all__: list[str] = ["HandlerPromptBuilderCompute"]
