# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a waiting placement reads: the lab-work caller's advertisements and its placement."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.model_host_capacity_advertisement import (
    ModelHostCapacityAdvertisement,
)
from omnimarket.models.model_lab_pool_place import ModelPlacement


class ProtocolLabPlacementSource(Protocol):
    """``LabWorkCaller`` is the one implementation."""

    async def collect(self, window: float) -> list[ModelHostCapacityAdvertisement]: ...

    def advertisements(self) -> list[ModelHostCapacityAdvertisement]: ...

    def place(self, **stated: object) -> ModelPlacement: ...


__all__ = ["ProtocolLabPlacementSource"]
