# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fetch one load read of a model server, remembering one that got no answer (OMN-18925).

A server that gives no HTTP answer costs the whole read timeout each time it is
asked. A read that got no answer is remembered for the number of seconds the
settings store record ``delegation_load_read_memory`` holds: inside that time the
same URL is not asked again and the read fails at once, saying so. With no
record, or one that cannot be read, nothing is remembered. A server that answered,
with an error status or anything else, is never remembered.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from time import monotonic

import httpx

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.models.delegation.model_load_read_memory import (
    ModelLoadReadMemory,
    ModelLoadScrape,
    ModelLoadScrapeRequest,
)

#: The settings store record that says how long an unanswered read is remembered.
LOAD_READ_MEMORY_OVERLAY_ID = "delegation_load_read_memory"

logger = logging.getLogger(__name__)

#: ``URL -> (remembered until, on the monotonic clock; why it gave no answer)``.
_unanswered: dict[str, tuple[float, str]] = {}

#: The reads of one decision run in parallel; the setting is read by one at a time.
_setting_lock = threading.Lock()


class LoadReadNotRepeatedError(httpx.TransportError):
    """The URL gave no answer a short time ago and was not asked again."""


def forget_unanswered_reads() -> None:
    """Forget every read remembered as unanswered."""
    _unanswered.clear()


def _memory_seconds() -> float | None:
    """The stored length of the memory, or ``None`` to remember nothing.

    Read where the customer reserve of the same load read is read: the declared
    store, else the lane's. A store or record that cannot be read is named in the
    log and never stops the load read.
    """
    # Imported here: the declared source pulls in the overlay readers.
    from omnimarket.handlers.overlay_store import declared_source

    try:
        store, _ = declared_source.resolve_declared_or_lane_store(
            LOAD_READ_MEMORY_OVERLAY_ID
        )
        return load_store_setting(
            LOAD_READ_MEMORY_OVERLAY_ID, ModelLoadReadMemory, store=store
        ).unanswered_read_memory_seconds
    except NodeOverlayNotFoundError:
        return None
    except NodeOverlayError as exc:
        logger.warning(
            "%s could not be read, unanswered load reads are not remembered: %s",
            LOAD_READ_MEMORY_OVERLAY_ID,
            exc,
        )
        return None


class HandlerUnansweredLoadRead:
    """One load-read fetch that is not repeated while its last one got no answer."""

    def handle(self, request: ModelLoadScrapeRequest) -> ModelLoadScrape:
        """The body the URL answered with.

        Raises ``httpx.HTTPError``, ``OSError`` or ``ValueError`` as the fetch
        does, and :class:`LoadReadNotRepeatedError` for a remembered URL.
        """
        memory = _unanswered.get(request.url)
        if memory is not None and monotonic() < memory[0]:
            raise LoadReadNotRepeatedError(
                f"not asked again, gave no answer earlier: {memory[1]}"
            )
        try:
            body = request.fetch(request.url)
        except (httpx.TransportError, OSError) as exc:
            with _setting_lock:
                seconds = _memory_seconds()
            if seconds is not None:
                _unanswered[request.url] = (
                    monotonic() + seconds,
                    f"{type(exc).__name__}: {exc}",
                )
            raise
        return ModelLoadScrape(body=body)

    def around(self, fetch: Callable[[str], str]) -> Callable[[str], str]:
        """``fetch`` behind :meth:`handle`, in the shape the load reader calls."""

        def _read(url: str) -> str:
            return self.handle(ModelLoadScrapeRequest(url=url, fetch=fetch)).body

        return _read


__all__: list[str] = [
    "LOAD_READ_MEMORY_OVERLAY_ID",
    "HandlerUnansweredLoadRead",
    "LoadReadNotRepeatedError",
    "forget_unanswered_reads",
]
