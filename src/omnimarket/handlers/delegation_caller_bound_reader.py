# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read how many delegation runs one job may have in flight on one host (OMN-18873).

The delegate client, in another repository, imports this module by name and calls
``read_caller_runs_in_flight`` and calls ``int()`` on the answer: the number, or ``None`` for no bound. It
never raises on a store fault; why a bound of 1 was given goes out as one logged warning.

It calls ``read_caller_wait_seconds`` the same way, for the seconds a call in an agent's shell waits for its run
before it hands the run over (OMN-20288). ``None`` is no stored time, and the call then waits until the run ends.

The store is the one the process declares, else the read ``onex settings get`` makes (the snapshot topic on the bus the
loader's overlay names): a host process declares no store, and reading only the declared one left the number unused.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_lane_overlay_store,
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


def _host_store(environ: Mapping[str, str] | None) -> ProtocolOverlayStore | None:
    """The declared store, else the snapshot read of ``onex settings get``; ``None`` when there is neither.

    ``files=True`` finds the loader's overlay where that command finds it: a lab host declares no overlay root and
    holds the overlay in its store root or overlay clone.
    """
    declared = declared_store_from_inputs(CALLER_BOUND_OVERLAY_ID, environ)
    if declared is not None:
        return declared
    try:
        lane = resolve_lane_overlay_store(
            os.environ if environ is None else environ, files=True
        )
    except Exception as exc:  # a pointer to the store that cannot be used is a store that did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{CALLER_BOUND_OVERLAY_ID}: the settings store did not answer; its bus could not be named "
            f"({type(exc).__name__})",
            overlay_id=CALLER_BOUND_OVERLAY_ID,
        ) from None
    return None if lane is None else lane.store


def read_caller_runs_in_flight(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int | None:
    """The stored number; ``None`` with no store or record; 1 when it cannot be read.

    A store whose number cannot be read gives the smallest number the setting accepts, so an unread bound never
    reads as none. ``None`` with no store is an install that declares none and names no bus for one.
    """
    try:
        document = _read_document(environ, store)
    except NodeOverlayError as exc:
        least = ModelDelegateCallerBoundOverlay.least_runs_in_flight()
        logger.warning(
            "%s: the settings store could not be read, so runs in flight per caller are held to %d, reason %s",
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
    """The stored waiting time; ``None`` with no store, record or time, or when it cannot be read.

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
    chosen = store if store is not None else _host_store(environ)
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
