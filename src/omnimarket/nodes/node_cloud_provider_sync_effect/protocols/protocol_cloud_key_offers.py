# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How another node asks the one question about a key and the cloud (OMN-28737)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_key_offer import (
    ModelCloudKeyOffer,
    ModelCloudKeyOfferRequest,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_provider_sync import (
    ModelCloudSyncResult,
)

__all__ = ["ProtocolCloudKeyOffers"]


class ProtocolCloudKeyOffers(Protocol):
    """HandlerCloudKeyOffer, for a caller that gets it from outside."""

    def handle(self, request: ModelCloudKeyOfferRequest) -> ModelCloudKeyOffer:
        """What a person says yes or no to."""
        raise NotImplementedError

    def accept(self, offer: ModelCloudKeyOffer) -> ModelCloudSyncResult:
        """A yes: send the key once."""
        raise NotImplementedError

    def decline(self, offer: ModelCloudKeyOffer) -> None:
        """A no: send nothing."""
        raise NotImplementedError
