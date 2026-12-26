# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put the stored time between two readings on one leg's config (OMN-28437)."""

from __future__ import annotations

from dataclasses import replace

from omnimarket.handlers.overlay_store.overlay_errors import (
    SETTINGS_UNLOADABLE_ERRORS,
)
from omnimarket.handlers.pr_landing_reading_setting import load_reading_interval
from omnimarket.handlers.scheduled_overlay_refusal import ScheduledOverlayRefusalLatch
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.core import (
    PrLandingOrchestratorConfig,
)

_REFUSALS = ScheduledOverlayRefusalLatch("node_pr_landing_orchestrator")


def with_stored_reading_interval(
    config: PrLandingOrchestratorConfig,
) -> PrLandingOrchestratorConfig:
    """The config with the stored interval; unread, the refusal is said by name."""
    if config.head_checks_poll_interval is not None:
        return config
    try:
        interval = load_reading_interval()
    except SETTINGS_UNLOADABLE_ERRORS as exc:
        _REFUSALS.refuse(exc)
        return config
    _REFUSALS.recovered()
    return replace(config, head_checks_poll_interval=interval)


__all__: list[str] = ["with_stored_reading_interval"]
