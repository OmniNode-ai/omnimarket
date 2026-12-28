# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCapturesRead: every operator capture since T, verbatim, oldest first (OMN-27481, RC.3)."""

from __future__ import annotations

from omnimarket.handlers.operator_capture_raw_rows import read_captures
from omnimarket.models.operator_capture import (
    ModelCapturesRead,
    ModelCapturesReadRequest,
)


class HandlerCapturesRead:
    def handle(self, request: ModelCapturesReadRequest) -> ModelCapturesRead:
        return read_captures(request)


__all__ = ["HandlerCapturesRead"]
