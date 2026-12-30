# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hourly tick of a pool host's second data volume: the ended lanes' run folders on it, and nothing else.

The shared six-hour pass gives the lane_results classes 500 s in all, and the runs folder on the second data volume
holds thousands of lane folders, so that pass read "time budget spent" and removed none of them (the unit's
last-run.json of 2026-12-20T00:20Z). This module is the pass of its own unit: the one age class named below, with a
budget of its own, so the class is bound in days (``keep_days`` is the overlay's) and in time (``BOUND_SECONDS``).
The unit declares the same class in the host install contract (``retention_class``); a class with no bound is refused
by ``validate_retention_class`` and by the contract test.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    main as tick_main,
)

AGE_CLASS = "lab-run-runs-nvme2"
KEEP_DAYS = 3
BOUND_SECONDS = 3000


def validate_retention_class(declared: Mapping[str, object]) -> None:
    """Refuse a declared retention class that has no day count or no time bound."""
    for field in ("age_class", "keep_days", "bound_seconds"):
        if not declared.get(field):
            raise ValueError(f"retention class declares no {field}")
    for field in ("keep_days", "bound_seconds"):
        value = declared[field]
        if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
            raise ValueError(f"retention class {field} is not a positive number")


def main(argv: list[str], handler: HandlerHostRetention | None = None) -> int:
    validate_retention_class(
        {
            "age_class": AGE_CLASS,
            "keep_days": KEEP_DAYS,
            "bound_seconds": BOUND_SECONDS,
        }
    )
    return tick_main(
        [
            *argv,
            "--class",
            "lane_results",
            "--age-class",
            AGE_CLASS,
            "--budget-seconds",
            str(BOUND_SECONDS),
        ],
        handler,
    )


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
