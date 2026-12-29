# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick orchestrator's Redpanda publisher for its compared and compare-failed events (OMN-23539).

It is the shared bus lane publisher (OMN-20866), with the overlay's workspace root expanded here.
"""

from __future__ import annotations

import os
from pathlib import Path

from omnimarket.handlers.bus_lane_event_publisher import BusLaneEventPublisher


class BusTickPublisher(BusLaneEventPublisher):
    """The shared publisher over a workspace root that may name ``~`` or a variable."""

    def _root_path(self) -> Path | None:
        return (
            Path(os.path.expanduser(os.path.expandvars(self._root)))
            if self._root
            else None
        )


__all__: list[str] = ["BusTickPublisher"]
