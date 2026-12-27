# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The mechanical render of one integration pass's batch (OMN-27670).

Pure: no clock read, no state, no I/O and no model. Every reading of the batch keeps its line, duplicates included;
keeping only the newest reading per change is the projection's job, not the render's.
"""

from __future__ import annotations

from omnimarket.models.integration_reading import (
    ModelIntegrationBatchRender,
    ModelIntegrationReadingBatch,
    render_reading_line,
)


class HandlerIntegrationBatchRender:
    """``handle(batch) -> render``."""

    def handle(
        self, request: ModelIntegrationReadingBatch
    ) -> ModelIntegrationBatchRender:
        return ModelIntegrationBatchRender(
            lines=tuple(render_reading_line(r) for r in request.readings)
        )


__all__ = ["HandlerIntegrationBatchRender"]
