# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read how many delegation runs one job may have in flight on one host (OMN-18873).

The delegate client, in another repository, imports this module by name and calls
``read_caller_runs_in_flight`` and calls ``int()`` on the answer: the number, or ``None`` for no bound. It
never raises on a store fault; why a bound of 1 was given goes out as one logged warning.

It calls ``read_caller_wait_seconds`` the same way, for the seconds a call in an agent's shell waits for its run
before it hands the run over (OMN-20288). ``None`` is no stored time, and the call then waits until the run ends.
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
        document = _read_document(environ, store)
    except NodeOverlayError as exc:
        least = ModelDelegateCallerBoundOverlay.least_runs_in_flight()
        logger.warning(
            "%s: runs in flight per caller set to %d, reason %s",
            CALLER_BOUND_OVERLAY_ID,
            least,
            _reason(exc),
        )
        return least
    return None if document is None else document.runs_in_flight


def read_caller_wait_seconds(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int | None:
    """The stored waiting time; ``None`` with no declared store, record or time, or when it cannot be read.

    The run goes on without the call, so an unread time costs an early hand-over and never an answer.
    """
    try:
        document = _read_document(environ, store)
    except NodeOverlayError as exc:
        logger.warning(
            "%s: no waiting time is used, reason %s",
            CALLER_BOUND_OVERLAY_ID,
            _reason(exc),
        )
        return None
    return None if document is None else document.wait_seconds


def _read_document(
    environ: Mapping[str, str] | None, store: ProtocolOverlayStore | None
) -> ModelDelegateCallerBoundOverlay | None:
    chosen = (
        store
        if store is not None
        else declared_store_from_inputs(CALLER_BOUND_OVERLAY_ID, environ)
    )
    if chosen is None:
        return None
    try:
        return load_store_setting(
            CALLER_BOUND_OVERLAY_ID,
            ModelDelegateCallerBoundOverlay,
            environ,
            store=chosen,
        )
    except NodeOverlayNotFoundError:
        return None


def _reason(exc: NodeOverlayError) -> str:
    unanswered = isinstance(exc, NodeOverlayStoreUnansweredError)
    return "store_unanswered" if unanswered else "record_invalid"


__all__ = [
    "CALLER_BOUND_OVERLAY_ID",
    "read_caller_runs_in_flight",
    "read_caller_wait_seconds",
]
