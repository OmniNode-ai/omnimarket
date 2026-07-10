# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for node_review_response_parser_compute (OMN-13210 / B1).

COMPUTE node. Pure transformation: normalizes one model's raw review response
into ``ModelReviewFinding`` instances via the A1-rehomed
``omnimarket.review.response_parser.parse_model_response`` primitive. No I/O.
"""

from __future__ import annotations

from omnimarket.nodes.node_review_response_parser_compute.models.model_review_response_parser import (
    ModelReviewResponseParserRequest,
)
from omnimarket.review.response_parser import ModelParseResult, parse_model_response


class HandlerResponseParserCompute:
    """COMPUTE: parse one model's raw review response into normalized findings."""

    async def handle(
        self, payload: ModelReviewResponseParserRequest
    ) -> ModelParseResult:
        """Parse the raw response. Pure; returns the result, emits nothing."""
        return parse_model_response(payload.raw_text, source_model=payload.source_model)


__all__: list[str] = ["HandlerResponseParserCompute"]
