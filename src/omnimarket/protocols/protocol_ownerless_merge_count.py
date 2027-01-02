# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The service the hourly version report asks for the merged changes without an owner."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_ownerless_merge_count import (
    ModelOwnerlessMergeCountComputeRequest,
    ModelOwnerlessMergeCountComputeResult,
)


@runtime_checkable
class ProtocolOwnerlessMergeCount(Protocol):
    """One method: the handler's ``handle``."""

    def handle(
        self, request: ModelOwnerlessMergeCountComputeRequest
    ) -> ModelOwnerlessMergeCountComputeResult: ...
