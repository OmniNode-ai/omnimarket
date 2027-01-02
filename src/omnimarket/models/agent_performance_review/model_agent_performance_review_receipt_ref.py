# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation receipt a saved review is attached to."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict


class ModelAgentPerformanceReviewReceiptRef(BaseModel):
    """Identify one `onex delegate` receipt without copying or changing it."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    run_id: UUID
    receipt_id: UUID
    correlation_id: UUID
