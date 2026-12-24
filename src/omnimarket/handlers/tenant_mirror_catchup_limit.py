# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the tenant-mirror catch-up limit from the settings store (OMN-22629).

The limit lives only in the store: no contract and no code holds a value.
A reading that cannot get one raises so the record is retried, not dead-lettered.
"""

from __future__ import annotations

import functools
from collections.abc import Mapping
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.tenant_mirror_catchup_policy import (
    ModelTenantMirrorCatchupLimit,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

#: The settings store record that holds the catch-up limit.
CATCHUP_LIMIT_OVERLAY_ID = "tenant_mirror_catchup_limit"


class TenantMirrorCatchupLimitUnreadError(RuntimeError):
    """Raised when the catch-up limit cannot be read from the store."""


def read_catchup_limit_seconds(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> float:
    """The stored catch-up limit in seconds, or raise if unreadable."""
    try:
        record = load_store_setting(
            CATCHUP_LIMIT_OVERLAY_ID,
            ModelTenantMirrorCatchupLimit,
            environ,
            store=store,
        )
    except NodeOverlayError as exc:
        raise TenantMirrorCatchupLimitUnreadError(
            f"Cannot read catch-up limit from overlay {CATCHUP_LIMIT_OVERLAY_ID!r}: "
            f"{exc}. The record is retried, not dead-lettered."
        ) from exc
    return record.limit_seconds


@functools.lru_cache(maxsize=1)
def stored_catchup_limit_seconds() -> float:
    """Return the cached catch-up limit in seconds."""
    return read_catchup_limit_seconds()


__all__ = [
    "CATCHUP_LIMIT_OVERLAY_ID",
    "TenantMirrorCatchupLimitUnreadError",
    "read_catchup_limit_seconds",
    "stored_catchup_limit_seconds",
]
