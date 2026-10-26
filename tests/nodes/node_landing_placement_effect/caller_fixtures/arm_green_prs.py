# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from __future__ import annotations

from typing import Any

ARM_ENABLE_EVENTS = (
    "AutoMergeEnabledEvent",
    "AutoSquashEnabledEvent",
    "AutoRebaseEnabledEvent",
)

ARM_DISABLE_EVENTS = ("AutoMergeDisabledEvent",)

ARM_SYSTEM_DISABLE_CODES = frozenset({"closed", "converted_to_draft"})


def disarmed_by_hand(events: Any) -> bool:
    """Whether the PR's latest auto-merge decision is a disable that holds it (OMN-20249).

    ``events`` is the ``nodes`` list of the ``armEvents`` timeline read. Fail closed: an unreadable
    list, an event with no ``createdAt`` or an unknown event type reads as held. An empty list (never
    armed) is not held. A disable with a reason in ``ARM_SYSTEM_DISABLE_CODES`` records no decision and
    is skipped, so the decision before it stands."""
    if not isinstance(events, list):
        return True
    decisions: list[tuple[str, str]] = []
    for ev in events:
        if not isinstance(ev, dict):
            return True
        kind = ev.get("__typename")
        stamp = ev.get("createdAt")
        if not isinstance(stamp, str) or not stamp.strip():
            return True
        if kind in ARM_ENABLE_EVENTS:
            decisions.append((stamp, "enable"))
        elif kind in ARM_DISABLE_EVENTS:
            code = str(ev.get("reasonCode") or "").strip().lower()
            if code not in ARM_SYSTEM_DISABLE_CODES:
                decisions.append((stamp, "disable"))
        else:
            return True
    if not decisions:
        return False
    decisions.sort(key=lambda d: d[0])
    return decisions[-1][1] == "disable"
