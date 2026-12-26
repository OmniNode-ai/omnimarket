# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``host_capacity`` overlay: load per core, free memory, swap and slot limits (OMN-23337).

Shape only here; the values are the deployment owner's, in ``<root>/host_capacity/overlay.yaml``. Every
key is required except ``hosts``, so a missing limit refuses naming the key and nothing falls back to a
number written in code. The CPU and I/O pressure bars are not the overlay's: they are the shared admission
limits of the settings store (OMN-28225).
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
    """Load and validate the overlay and the shared pressure limits; refuses naming the missing or invalid key."""
    document = load_structured_overlay(OVERLAY_ID, ModelHostCapacityLimits, environ)
    bars = load_admit_bars(environ)
    return ModelHostCapacityBars.model_validate(
        {
            **document.model_dump(),
            "max_cpu_psi": bars.max_cpu_psi,
            "max_io_psi": bars.max_io_psi,
            "max_io_full_psi": bars.max_io_full_psi,
        }
    )
