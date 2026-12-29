# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The service a scheduled run asks whether its versions row was delivered."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.model_versions_row_delivery import (
    ModelVersionsRowDeliveryComputeRequest,
    ModelVersionsRowDeliveryComputeResult,
)


@runtime_checkable
class ProtocolVersionsRowDelivery(Protocol):
    """One method: the handler's ``handle``."""

    def handle(
        self, request: ModelVersionsRowDeliveryComputeRequest
    ) -> ModelVersionsRowDeliveryComputeResult: ...
