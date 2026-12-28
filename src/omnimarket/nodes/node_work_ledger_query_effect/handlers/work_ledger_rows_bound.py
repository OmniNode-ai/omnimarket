# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounded rows window of node_work_ledger_query_effect (OMN-23541).

A ``rows`` query with no ``since`` used to read the whole ``work_ledger_rows``
table and filter afterwards. The window's start is ``until - window``; the
window's days come from the node's overlay field ``default_rows_window_days``
(positive int), falling back to the contract's
``work_ledger_query.rows_default_window_days``. The number is never in code.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
)

NODE_NAME = "node_work_ledger_query_effect"
OVERLAY_FILE_ENV = "ONEX_LEDGER_QUERY_OVERLAY"


class ModelRowsWindowOverlay(BaseModel):
    """The deployment fact of the bounded rows window; no key has a default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    default_rows_window_days: int = Field(ge=1)
    # The default count cap of a rows read; absent means the contract's rows_default_limit.
    default_rows_limit: int | None = Field(default=None, ge=1)
    # The held rows window (OMN-24031): optional, read by work_ledger_rows_window_cache; absent
    # means the contract's work_ledger_query.rows_window_cache values.
    rows_window_cache_ttl_seconds: int | None = Field(default=None, ge=1)
    rows_window_cache_max_windows: int | None = Field(default=None, ge=1)
    rows_window_cache_max_read_windows: int | None = Field(default=None, ge=1)
    # The longest window a read may ask for (OMN-26609); absent means the contract's rows_max_window_days.
    max_rows_window_days: int | None = Field(default=None, ge=1)


def _contract_window_days(contract_path: Path) -> int:
    """The contract's ``work_ledger_query.rows_default_window_days`` (positive int)."""
    contract = read_contract(contract_path)
    section = contract.get("work_ledger_query") or {}
    days = section.get("rows_default_window_days")
    if not isinstance(days, int) or isinstance(days, bool) or days < 1:
        raise ValueError(
            "work_ledger_query.rows_default_window_days must be a positive int"
        )
    return days


def load_rows_windows(
    contract_path: Path, environ: Mapping[str, str] | None = None
) -> tuple[timedelta, timedelta]:
    """The window a rows read with no since reads back, and the longest window any read may ask for.

    Each is the settings document's value when it gives one, else the contract's (OMN-23541,
    OMN-26609). An invalid document raises; it never silently falls back to the contract.
    """
    try:
        overlay = load_structured_overlay(
            NODE_NAME, ModelRowsWindowOverlay, environ, file_env=OVERLAY_FILE_ENV
        )
    except NodeOverlayNotFoundError:
        overlay = None
    default_days = (
        _contract_window_days(contract_path)
        if overlay is None
        else overlay.default_rows_window_days
    )
    max_days = None if overlay is None else overlay.max_rows_window_days
    if max_days is None:
        declared = _contract_setting(contract_path, "rows_max_window_days")
        if not isinstance(declared, int) or isinstance(declared, bool) or declared < 1:
            raise ValueError(
                "work_ledger_query.rows_max_window_days must be a positive int"
            )
        max_days = declared
    return timedelta(days=default_days), timedelta(days=max_days)


def _contract_rows_limit(contract_path: Path) -> int:
    """The contract's ``work_ledger_query.rows_default_limit`` (positive int)."""
    contract = read_contract(contract_path)
    section = contract.get("work_ledger_query") or {}
    limit = section.get("rows_default_limit")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("work_ledger_query.rows_default_limit must be a positive int")
    return limit


def load_rows_limit(
    contract_path: Path, environ: Mapping[str, str] | None = None
) -> int:
    """The default count cap of a rows read: the overlay's, else the contract's."""
    try:
        overlay = load_structured_overlay(
            NODE_NAME, ModelRowsWindowOverlay, environ, file_env=OVERLAY_FILE_ENV
        )
    except NodeOverlayNotFoundError:
        return _contract_rows_limit(contract_path)
    if overlay.default_rows_limit is not None:
        return overlay.default_rows_limit
    return _contract_rows_limit(contract_path)


def _contract_setting(contract_path: Path, key: str) -> object:
    contract = read_contract(contract_path)
    return (contract.get("work_ledger_query") or {}).get(key)


def load_full_read_allowed(contract_path: Path) -> bool:
    """The contract's ``work_ledger_query.rows_full_read_allowed``: may a ``full`` read take the whole table."""
    allowed = _contract_setting(contract_path, "rows_full_read_allowed")
    if not isinstance(allowed, bool):
        raise ValueError("work_ledger_query.rows_full_read_allowed must be a bool")
    return allowed


def load_shape_log_over_rows(contract_path: Path) -> int:
    """The contract's ``work_ledger_query.rows_shape_log_over_rows``: a read over it logs its request shape."""
    rows = _contract_setting(contract_path, "rows_shape_log_over_rows")
    if not isinstance(rows, int) or isinstance(rows, bool) or rows < 1:
        raise ValueError(
            "work_ledger_query.rows_shape_log_over_rows must be a positive int"
        )
    return rows


def full_read_of_table(request: ModelWorkLedgerQueryRequest) -> bool:
    """True when a rows read sets ``full`` and names no start: the whole table, unpaged."""
    return (
        request.query is EnumWorkLedgerQueryKind.ROWS
        and request.full
        and request.since is None
        and request.page_size is None
        and request.row_ref is None
        and request.history is None
    )


def load_rows_read_bound(contract_path: Path) -> int:
    """The contract's ``work_ledger_query.rows_read_bound``: most rows one rows read may take from the store."""
    contract = read_contract(contract_path)
    section = contract.get("work_ledger_query") or {}
    bound = section.get("rows_read_bound")
    if not isinstance(bound, int) or isinstance(bound, bool) or bound < 1:
        raise ValueError("work_ledger_query.rows_read_bound must be a positive int")
    return bound


def count_bounded(request: ModelWorkLedgerQueryRequest) -> bool:
    """True when a rows read takes the default count cap: no limit, page, history or full flag."""
    return (
        request.query is EnumWorkLedgerQueryKind.ROWS
        and request.limit is None
        and request.page_size is None
        and request.history is None
        and not request.full
    )


def bounded_since(
    request: ModelWorkLedgerQueryRequest, until: datetime, window: timedelta
) -> datetime | None:
    """The effective start of a bounded rows query, else None.

    Bounded only when the query is ``rows`` with no ``full`` flag, ``since``, ``row_ref`` or
    ``history``; every other request is not bounded and behaves as before. An explicit ``since``
    is a range the caller named (the lab alarm's sliding poll, a history range): it is read as
    named, and a read over ``rows_shape_log_over_rows`` logs its shape so the caller can be found.
    """
    if (
        request.query is EnumWorkLedgerQueryKind.ROWS
        and not request.full
        and request.since is None
        and request.row_ref is None
        and request.history is None
    ):
        return until - window
    return None
