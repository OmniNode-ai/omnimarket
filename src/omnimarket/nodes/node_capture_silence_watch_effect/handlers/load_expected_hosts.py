# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the expected hosts from the settings store the process declares (OMN-28247)."""

import os

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.models.overlay_documents.model_capture_silence_expected_hosts_overlay import (
    CAPTURE_SILENCE_EXPECTED_HOSTS_OVERLAY_ID,
    ModelCaptureSilenceExpectedHostsOverlay,
)


def load_expected_hosts() -> tuple[str, ...]:
    """The declared names, once each, sorted. Raises when unset, unreadable or invalid."""
    setting = load_store_setting(
        CAPTURE_SILENCE_EXPECTED_HOSTS_OVERLAY_ID,
        ModelCaptureSilenceExpectedHostsOverlay,
        store=declared_source.resolve_declared_overlay_store(os.environ),
    )
    return tuple(sorted(set(setting.expected_hosts)))
