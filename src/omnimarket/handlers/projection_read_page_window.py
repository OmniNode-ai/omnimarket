# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``window`` read of one projection page (OMN-24458)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

log = logging.getLogger(__name__)


class InvalidWindowError(ValueError):
    """A ``window`` that is not a whole number of hours or days."""


_WINDOW_UNIT_SECONDS = {"h": 3600, "d": 86400}

# The undated-row count scans every row of a text freshness column, so on a deep
# history it is the slowest part of the read (OMN-27729). The count is advisory:
# the page waits this long for it and answers without it past that.
UNDATED_COUNT_BUDGET_SECONDS = 0.5


def parse_window_seconds(window: str) -> int:
    """``24h`` or ``7d`` as seconds; anything else is an :class:`InvalidWindowError`."""
    text = window.strip().lower()
    unit = text[-1:]
    count = text[:-1]
    if unit not in _WINDOW_UNIT_SECONDS or not count.isdigit() or int(count) < 1:
        raise InvalidWindowError(
            f"window {window!r} is not a whole number of hours or days (for example 24h or 7d)"
        )
    return int(count) * _WINDOW_UNIT_SECONDS[unit]


def window_read_kwargs(window_seconds: int | None, limit: int) -> dict[str, int]:
    """The bound a windowed read hands the row source: the window and one row more than the page, so the page knows it is cut. A read with no window hands it nothing."""
    if window_seconds is None:
        return {}
    return {"window_seconds": window_seconds, "row_cap": limit + 1}


def window_body(
    window: str | None,
    window_seconds: int | None,
    rows_read: int,
    undated_rows: int | None = None,
) -> dict[str, Any] | None:
    """What the page says about its window: the request, the bound and the rows the store read.

    ``undated_rows`` names the rows a text freshness column left out of the window
    because their value is not an instant; it is absent when the source cannot count them.
    """
    if window is None or window_seconds is None:
        return None
    body: dict[str, Any] = {
        "requested": window,
        "seconds": window_seconds,
        "rows_read": rows_read,
    }
    if undated_rows is not None:
        body["undated_rows"] = undated_rows
    return body


async def window_page(
    source: Any, cfg: Any, tenant_id: str | None, window: str | None, rows: list[Any]
) -> dict[str, Any] | None:
    """:func:`window_body` with the rows the source left out as no instant.

    A source that cannot count them, or whose count fails after the page was
    read, leaves ``undated_rows`` absent and says so in the log.
    """
    window_seconds = parse_window_seconds(window) if window is not None else None
    counter = getattr(source, "undated_window_rows", None)
    undated = None
    if counter is not None:
        try:
            undated = await asyncio.wait_for(
                counter(cfg, tenant_id=tenant_id), UNDATED_COUNT_BUDGET_SECONDS
            )
        except TimeoutError:
            log.warning(
                "window undated-row count left out: over its %.1f s budget",
                UNDATED_COUNT_BUDGET_SECONDS,
            )
        except Exception as exc:  # the page was read; its count is advisory
            log.warning("window undated-row count unavailable: %r", exc)
    return window_body(window, window_seconds, len(rows), undated)
