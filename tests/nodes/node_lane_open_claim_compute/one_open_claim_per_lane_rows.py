# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed rows of a decision table, and ledger rows as the lane runner writes them."""

from __future__ import annotations

from typing import Any
from uuid import uuid4


def claim_fact(
    position: int,
    run: str,
    stamp: str = "2026-12-01T10:00:00Z",
    *,
    runner: bool = True,
    child: bool = False,
) -> dict[str, Any]:
    return {
        "position": position,
        "kind": "claim",
        "stamp": stamp,
        "run": run,
        "is_runner": runner,
        "is_child": child,
        "closed_position": None,
    }


def closing_fact(
    position: int,
    closes: int | None,
    run: str = "",
    stamp: str = "2026-12-01T11:00:00Z",
    *,
    runner: bool = True,
) -> dict[str, Any]:
    return {
        "position": position,
        "kind": "closing",
        "stamp": stamp,
        "run": run,
        "is_runner": runner,
        "is_child": False,
        "closed_position": closes,
    }


def claim_row(
    lane: str,
    run: str | None,
    stamp: str,
    *,
    actor: str = "script:onex-remote-lane",
    host: str = "h1",
    ticket: str = "OMN-1",
    parent_ticket: str | None = None,
) -> str:
    """One CLAIM row; ``req=`` is left to the sender."""
    parent = f" | parent_ticket={parent_ticket}" if parent_ticket else ""
    run_cell = f" | run={run}" if run else ""
    return (
        f"{stamp} | CLAIM | lane={lane} | ticket={ticket}{parent} | actor={actor}"
        " | model=m1 | est ~1 lane-hours; displaces x; (OMN-1)"
        f" | host={host}{run_cell} | worktree=none | req={{req}} | probe"
    )


def terminal_row(
    lane: str, run: str | None, stamp: str, closes: str | None = None
) -> str:
    """The closing row the launching host writes; ``closes`` is the stamp it names."""
    named = f" | closes-CLAIM={closes}" if closes else ""
    run_cell = f" | run={run}" if run else ""
    return (
        f"{stamp} | TERMINAL | lane={lane} | ticket=OMN-1 | actor=agent:remote-lane"
        f" | model=m1 | friction=none{named} | outcome=done{run_cell}"
        " | delegated=0 delegation_reason=not-attempted:done | req={req} | done"
    )


def new_lane() -> str:
    return f"lane-{uuid4().hex[:8]}"
