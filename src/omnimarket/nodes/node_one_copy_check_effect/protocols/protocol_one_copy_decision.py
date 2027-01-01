# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pure decision the effect resolves from the container (OMN-24558)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_one_copy_check import (
    ModelOneCopyCheckRequest,
    ModelOneCopyCheckResult,
)


class ProtocolOneCopyDecision(Protocol):
    def handle(self, request: ModelOneCopyCheckRequest) -> ModelOneCopyCheckResult: ...
