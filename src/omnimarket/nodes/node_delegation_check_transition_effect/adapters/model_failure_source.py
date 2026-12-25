# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the stored bound and the window's attempt records of delegation_events (OMN-18925).

The bound, the window and the row limit are the ``node_delegation_health_compute`` settings document; the rows are read
through the tenant row reader the ``delegation_eval_sources`` document binds. Every miss is a typed unreadable reason.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta

from omnimarket.handlers.delegation_eval_read_binding import build_tenant_row_query
from omnimarket.handlers.delegation_model_failure_share import tally_attempts
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_delegation_model_failure_share import (
    ModelModelFailureBound,
)
from omnimarket.models.overlay_documents.model_delegation_health_overlay import (
    ModelDelegationHealthOverlay,
)
from omnimarket.nodes.node_delegation_check_transition_effect.protocols import (
    ModelModelFailureReading,
)
from omnimarket.protocols.protocol_tenant_row_query import ProtocolTenantRowQuery

SETTINGS_ID = "node_delegation_health_compute"
TABLE = "delegation_events"
ORDER_COLUMN = "timestamp"


def _history(value: object) -> list[Mapping[str, object]]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list):
        return []
    return [a for a in value if isinstance(a, Mapping)]


class StoreModelFailureSource:
    """The settings store's bound over the newest rows of delegation_events."""

    def __init__(
        self,
        environ: Mapping[str, str] | None = None,
        *,
        settings: Callable[[], ModelDelegationHealthOverlay] | None = None,
        open_reader: Callable[[], ProtocolTenantRowQuery] | None = None,
    ) -> None:
        self._settings = settings or (
            lambda: load_store_setting(
                SETTINGS_ID, ModelDelegationHealthOverlay, environ
            )
        )
        self._open_reader = open_reader or (
            lambda: build_tenant_row_query(None, environ)
        )

    def read(self, now: datetime) -> ModelModelFailureReading:
        try:
            stored = self._settings()
        except NodeOverlayError as exc:
            return ModelModelFailureReading(unreadable=str(exc)[:240])
        share, minimum = (
            stored.model_failure_share_percent,
            stored.model_failure_min_attempts,
        )
        window, limit = (
            stored.model_failure_window_minutes,
            stored.model_failure_row_limit,
        )
        if share is None or minimum is None or window is None or limit is None:
            return ModelModelFailureReading(
                unreadable=f"{SETTINGS_ID}: the settings store holds no model failure "
                "share, minimum attempts, window and row limit"
            )
        start = now - timedelta(minutes=window)
        try:
            reader = self._open_reader()
            try:
                rows = reader.query(
                    TABLE, order_by=ORDER_COLUMN, descending=True, limit=limit
                )
            finally:
                with contextlib.suppress(Exception):
                    reader.close()
            stamps = [row[ORDER_COLUMN] for row in rows]
            inside = [
                _history(row.get("attempt_history"))
                for row, stamp in zip(rows, stamps, strict=True)
                if isinstance(stamp, datetime)
                and stamp > start
                and not row.get("is_shadow")
            ]
            truncated = len(rows) >= limit and all(
                isinstance(s, datetime) and s > start for s in stamps
            )
        except Exception as exc:  # any read failure is one fact: the rows were not read
            return ModelModelFailureReading(
                unreadable=f"delegation_events not read: {type(exc).__name__}"
            )
        if truncated:
            return ModelModelFailureReading(
                unreadable="the stored row limit ends before the window starts"
            )
        return ModelModelFailureReading(
            bound=ModelModelFailureBound(share_percent=share, min_attempts=minimum),
            counts=tally_attempts(inside),
            window_minutes=window,
        )


__all__ = ["StoreModelFailureSource"]
