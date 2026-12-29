# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name every difference between two counted passes over the same jobs.

The look must not change what is started: the same lanes, as often, in the same order, with the same
argument, environment and task text, and the step's own answer, queue and ledger rows. The look's rows,
their count and what it prints belong to the look and are not compared.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any


def differences(without: Mapping[str, Any], seen: Mapping[str, Any]) -> list[str]:
    """The differences of ``seen`` from ``without``, each named; none returns an empty list."""
    before, after = without["starts"], seen["starts"]
    found: list[str] = []
    if len(before) != len(after):
        found.append(f"start count: {len(before)} != {len(after)}")
    before_lanes = [start["lane"] for start in before]
    after_lanes = [start["lane"] for start in after]
    missing = Counter(before_lanes) - Counter(after_lanes)
    extra = Counter(after_lanes) - Counter(before_lanes)
    found += [f"missing start: {lane}" for lane in missing.elements()]
    found += [f"extra start: {lane}" for lane in extra.elements()]
    if not missing and not extra:
        for position, (first, second) in enumerate(
            zip(before_lanes, after_lanes, strict=True), start=1
        ):
            if first != second:
                found.append(
                    f"order: position {position} is {first} without and {second} with"
                )
                break
    others: dict[str, Mapping[str, Any]] = {}
    for start in after:
        others.setdefault(start["lane"], start)
    for lane in dict.fromkeys(before_lanes):
        if (other := others.get(lane)) is None:
            continue
        first_start = next(start for start in before if start["lane"] == lane)
        found += [
            f"{lane}: {field} differs"
            for field in ("argv", "env", "text")
            if first_start[field] != other[field]
        ]
    found += [
        f"{key} differs"
        for key in ("answer", "queue", "ledger")
        if without[key] != seen[key]
    ]
    return found
