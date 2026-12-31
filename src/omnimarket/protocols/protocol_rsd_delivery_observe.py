# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The service the delivery family calls to name the next step of one change."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.rsd_delivery.model_next_step import (
    ModelRsdDeliveryObserveComputeRequest,
    ModelRsdDeliveryObserveComputeResult,
)


@runtime_checkable
class ProtocolRsdDeliveryObserve(Protocol):
    """One method: the handler's handle."""

    def handle(
        self, request: ModelRsdDeliveryObserveComputeRequest
    ) -> ModelRsdDeliveryObserveComputeResult: ...
