# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRawRows: every operator prompt as raw ledger rows, whole (OMN-27481, RC.3)."""

from __future__ import annotations

from omnimarket.handlers.operator_capture_raw_rows import build_raw_rows
from omnimarket.models.operator_capture import (
    ModelRawRows,
    ModelRawRowsRequest,
)


class HandlerRawRows:
    def handle(self, request: ModelRawRowsRequest) -> ModelRawRows:
        return build_raw_rows(request)


__all__ = ["HandlerRawRows"]
