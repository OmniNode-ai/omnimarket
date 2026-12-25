# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which tickets the lab fill holds back and the order it sends the rest in (OMN-24520).

Pure rules over facts the caller read: ledger TERMINAL rows, ticket feed issues and the ``fill_priority`` overlay.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any

from omnimarket.nodes.node_idle_slot_fill_effect.models.model_idle_slot_fill_overlay import (
    ModelFillPriorityOverlay,
)

# the lane names the fill gives a ticket it sends
_FILL_LANE = re.compile(r"fill-(?:ticket|readback)-(OMN-\d+)-\d{8}T\d{4}Z")
_CELL = re.compile(r"(?:^|\| )([\w-]+)=([^|]*)")


def _matches(outcome: str, entries: Iterable[str]) -> bool:
    return any(outcome == e or outcome.startswith(f"{e}-") for e in entries)


def ledger_holds(
    priority: ModelFillPriorityOverlay, rows: Iterable[str], now: datetime
) -> dict[str, str]:
    """ticket -> why its newest fill lane's TERMINAL row keeps it from being sent again."""
    newest: dict[str, tuple[datetime, str, str]] = {}
    for row in rows:
        parts = row.split(" | ", 2)
        if len(parts) < 3 or parts[1] != "TERMINAL":
            continue
        cells = {m[1]: m[2].strip() for m in _CELL.finditer(row)}
        lane = _FILL_LANE.fullmatch(cells.get("lane", ""))
        if lane is None or "outcome" not in cells:
            continue
        try:
            ended = datetime.strptime(parts[0], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=now.tzinfo
            )
        except ValueError:
            continue
        if ended <= now and (lane[1] not in newest or ended >= newest[lane[1]][0]):
            newest[lane[1]] = (ended, cells["lane"], cells["outcome"])
    held: dict[str, str] = {}
    for ticket, (ended, name, outcome) in newest.items():
        for label, outcomes, hours in (
            ("settled", priority.settled_outcomes, priority.settled_hold_hours),
            ("retry-wait", priority.retry_outcomes, priority.retry_hold_hours),
        ):
            if _matches(outcome, outcomes) and now - ended < timedelta(hours=hours):
                held[ticket] = f"{label}: {name} ended {outcome}"
                break
    return held


def issue_holds(
    priority: ModelFillPriorityOverlay, issues: Iterable[Mapping[str, Any]]
) -> dict[str, str]:
    """ticket -> why an open blocker or a hold label keeps it from being sent; ``issues`` are normalized feed rows."""
    labels = {label.lower() for label in priority.hold_labels}
    held: dict[str, str] = {}
    for issue in issues:
        if issue["blocked_by"]:
            held[issue["id"]] = f"blocked: by {', '.join(issue['blocked_by'])}"
        elif found := sorted(labels & {str(x).lower() for x in issue["labels"]}):
            held[issue["id"]] = f"held: label {', '.join(found)}"
    return held


def class_of(priority: ModelFillPriorityOverlay, ticket: str) -> str:
    return priority.class_rows.get(ticket, priority.rest_class)


def order_by_class(
    priority: ModelFillPriorityOverlay, items: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Re-seat the ticket and readback items in class order, stably; every other item keeps its place."""
    rank = {name: n for n, name in enumerate(priority.class_order)}
    seats = [n for n, i in enumerate(items) if i.get("kind") in ("ticket", "readback")]
    ordered = sorted(
        (items[n] for n in seats),
        key=lambda i: rank.get(
            class_of(priority, str(i.get("ticket") or "")), len(rank)
        ),
    )
    out = list(items)
    for seat, item in zip(seats, ordered, strict=True):
        out[seat] = item
    return out


def class_counts(priority: ModelFillPriorityOverlay, tickets: Iterable[str]) -> str:
    """``<class>:<n>+...`` in send order, ``none`` when no ticket was sent."""
    sent = [class_of(priority, t) for t in tickets]
    return (
        "+".join(
            f"{name}:{sent.count(name)}"
            for name in (*priority.class_order, priority.rest_class)
            if name in sent
        )
        or "none"
    )
