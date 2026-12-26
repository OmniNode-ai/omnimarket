# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the time between two readings of a landing row from the settings store (OMN-28437).

The record is ``pr_landing_reading`` and its key ``reading_interval_seconds``, an
integer number of seconds. No code or contract holds a value: a store that has no
record, or does not answer, refuses with the record and key named.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.overlay_documents.model_pr_landing_reading_overlay import (
    ModelPrLandingReadingOverlay,
)

PR_LANDING_READING_RECORD = "pr_landing_reading"
PR_LANDING_READING_KEY = "reading_interval_seconds"


def load_reading_interval(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> timedelta:
    """The stored interval, or a ``NodeOverlayError`` that names the setting."""
    overlay = load_store_setting(
        PR_LANDING_READING_RECORD,
        ModelPrLandingReadingOverlay,
        environ,
        store=store,
        missing_message=(
            f"{PR_LANDING_READING_RECORD}.{PR_LANDING_READING_KEY} "
            "(integer, seconds) is not set in the settings store"
        ),
    )
    return timedelta(seconds=overlay.reading_interval_seconds)


__all__: list[str] = [
    "PR_LANDING_READING_KEY",
    "PR_LANDING_READING_RECORD",
    "load_reading_interval",
]
