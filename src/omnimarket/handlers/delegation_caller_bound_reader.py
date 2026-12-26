# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read how many delegation runs one job may have in flight on one host (OMN-18873).

The delegate client, in another repository, imports this module by name and calls
``read_caller_runs_in_flight`` and calls ``int()`` on the answer: the number, or ``None`` for no bound. It
never raises on a store fault; why a bound of 1 was given goes out as one logged warning.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.overlay_documents.model_delegate_caller_bound_overlay import (
    ModelDelegateCallerBoundOverlay,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

logger = logging.getLogger(__name__)

#: The settings store record that holds the number.
CALLER_BOUND_OVERLAY_ID = "delegate_caller_bound"


def read_caller_runs_in_flight(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int | None:
    """The stored number; ``None`` with no declared store or record; 1 when it cannot be read.

    A declared store whose number cannot be read gives the smallest number the setting accepts, so an unread
    bound never reads as none.
    """
    try:
        chosen = (
            store
            if store is not None
            else declared_store_from_inputs(CALLER_BOUND_OVERLAY_ID, environ)
        )
        if chosen is None:
            return None
        document = load_store_setting(
            CALLER_BOUND_OVERLAY_ID,
            ModelDelegateCallerBoundOverlay,
            environ,
            store=chosen,
        )
    except NodeOverlayNotFoundError:
        return None
    except NodeOverlayError as exc:
        least = ModelDelegateCallerBoundOverlay.least_runs_in_flight()
        reason = (
            "store_unanswered"
            if isinstance(exc, NodeOverlayStoreUnansweredError)
            else "record_invalid"
        )
        logger.warning(
            "%s: runs in flight per caller set to %d, reason %s",
            CALLER_BOUND_OVERLAY_ID,
            least,
            reason,
        )
        return least
    return document.runs_in_flight


__all__ = ["CALLER_BOUND_OVERLAY_ID", "read_caller_runs_in_flight"]
