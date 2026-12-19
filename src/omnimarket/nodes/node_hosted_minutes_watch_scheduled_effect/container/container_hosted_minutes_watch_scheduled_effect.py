# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one place that builds this node's handler and the watch it runs."""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.handlers.handler_hosted_minutes_watch_scheduled import (
    HandlerHostedMinutesWatchScheduled,
)
from omnimarket.nodes.node_hosted_minutes_watch_scheduled_effect.settings import (
    ALERT_FRACTION,
    INCLUDED_MINUTES,
)
from omnimarket.nodes.node_private_hosted_minutes_watch_effect.handlers import (
    HandlerPrivateHostedMinutesWatch,
)
from omnimarket.nodes.node_private_hosted_minutes_watch_effect.models import (
    ModelHostedMinutesOverlay,
)

_LIMITS = ModelHostedMinutesOverlay(
    included_minutes=INCLUDED_MINUTES, alert_fraction=ALERT_FRACTION
)


def build_private_watch(**boundaries: Any) -> HandlerPrivateHostedMinutesWatch:
    """The private watch holding the 50,000 minute limit and the 80 percent alert; boundaries are its constructor's."""
    return HandlerPrivateHostedMinutesWatch(
        overlay_loader=lambda: _LIMITS, **boundaries
    )


def build_handler_hosted_minutes_watch_scheduled() -> (
    HandlerHostedMinutesWatchScheduled
):
    """Build the handler over the private watch."""
    return HandlerHostedMinutesWatchScheduled(watch=build_private_watch())
