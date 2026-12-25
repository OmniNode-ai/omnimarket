# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation writer's aggregate republish interval, from the settings store (OMN-23369)."""

from __future__ import annotations

import logging

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.overlay_documents.model_delegation_aggregate_republish_overlay import (
    ModelDelegationAggregateRepublishOverlay,
)

logger = logging.getLogger(__name__)

OVERLAY_ID = "delegation_aggregate_republish"


def load_republish_interval_s(*, store: ProtocolOverlayStore | None = None) -> float:
    """The stored interval; 0.0, publish without waiting, when the store holds no record.

    A declared store that does not answer, and an invalid record, raise.
    """
    overlay = load_store_setting(
        OVERLAY_ID,
        ModelDelegationAggregateRepublishOverlay,
        process_environment(),
        store=store,
        default=ModelDelegationAggregateRepublishOverlay(),
    )
    if overlay.interval_seconds is None:
        logger.warning(
            "OMN-23369: no %s record; aggregate views publish off the commit path "
            "with no interval between them",
            OVERLAY_ID,
        )
        return 0.0
    return overlay.interval_seconds
