# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``host_capacity`` overlay: load per core, free memory, swap and slot limits (OMN-23337).

Shape only here; the values are the deployment owner's, in ``<root>/host_capacity/overlay.yaml``. Every
key is required except ``hosts``, so a missing limit refuses naming the key and nothing falls back to a
number written in code. The shared CPU and I/O pressure limits and per-drive write limit come from the
settings store.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.handlers.admit_bars_overlay import load_admit_bars
from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.model_host_capacity import (
    ModelHostCapacityBars,
    ModelHostCapacityLimits,
)

OVERLAY_ID = "host_capacity"


def load_host_capacity_limits(
    environ: Mapping[str, str] | None = None,
) -> ModelHostCapacityBars:
    """Load the overlay and shared pressure and write limits, naming any unread key."""
    document = load_structured_overlay(OVERLAY_ID, ModelHostCapacityLimits, environ)
    return ModelHostCapacityBars.model_validate(
        {
            **document.model_dump(),
            **load_admit_bars(environ).model_dump(
                include={"max_cpu_psi", "max_io_psi", "max_lane_write_depth"}
            ),
        }
    )
