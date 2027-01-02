# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the three step decisions of OMN-28694 through their handlers, and build their typed input rows."""

from __future__ import annotations

import importlib
from collections.abc import Sequence
from typing import Any

_HANDLERS = "omnimarket.nodes.node_lane_open_claim_compute.handlers."
_MODELS = "omnimarket.models.model_lane_open_claim"
RUNNER = "script:onex-remote-lane"
STAMP = "2026-12-01T10:00:00Z"


def _ask(stem: str, name: str, field: str, **values: Any) -> Any:
    handler = getattr(
        importlib.import_module(f"{_HANDLERS}handler_lane_open_claim_{stem}_compute"),
        f"HandlerLaneOpenClaim{name}Compute",
    )()
    request = getattr(
        importlib.import_module(_MODELS),
        f"ModelLaneOpenClaim{name}ComputeRequest",
    )(**values)
    return getattr(handler.handle(request), field).model_dump(mode="json")


def row(
    row_id: int,
    row_type: str = "CLAIM",
    lane: str = "a",
    run: str = "r1",
    *,
    stamp: str = STAMP,
    actor: str = RUNNER,
    host: str = "h1",
    parent: str = "",
) -> dict[str, Any]:
    return {
        "row_id": row_id,
        "row_type": row_type,
        "lane": lane,
        "stamp": stamp,
        "run": run,
        "actor": actor,
        "host": host,
        "parent_ticket": parent,
    }


def stored(seq: int | None, db_minute: int, values: dict[str, Any]) -> dict[str, Any]:
    return {
        "fact": {
            "text": f"row {values['row_id']}",
            "ledger_seq": seq,
            "db_time": f"2026-12-01T10:{db_minute:02d}:00Z",
        },
        "row": values,
    }


def plan(
    rows: Sequence[dict[str, Any]],
    setting: str = "refuse",
    storage: str = "database",
    prior: str = "none",
) -> dict[str, Any]:
    return _ask(
        "plan",
        "Plan",
        "plan_lane_checks",
        rows=tuple(rows),
        setting=setting,
        storage=storage,
        prior=prior,
    )


def prepare(
    history: Sequence[dict[str, Any]],
    earlier: Sequence[dict[str, Any]] = (),
    *,
    lane: str = "a",
    asked_run: str = "r9",
    read: str = "read",
    resolved: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    return _ask(
        "history",
        "History",
        "prepare_lane_history",
        stored=tuple(history),
        earlier=tuple(earlier),
        lane=lane,
        asked_run=asked_run,
        read=read,
        resolved=tuple(resolved),
    )


def resolution(order: Sequence[int], *closes: tuple[int, int | None]) -> dict[str, Any]:
    return {
        "row_ids": tuple(order),
        "closes": tuple(
            {"closing_row_id": closing, "claim_row_id": claim}
            for closing, claim in closes
        ),
    }


def orders_of(prepared: dict[str, Any]) -> list[tuple[int, ...]]:
    return sorted(tuple(order["row_ids"]) for order in prepared["orders"])


def outcome(
    state: str = "ready",
    answers: Sequence[tuple[str, tuple[int, ...]]] = (("accept", ()),),
    orders: Sequence[tuple[int, ...]] | None = None,
    lane: str = "a",
) -> dict[str, Any]:
    """One check's outcome; an answer is a verdict and the outstanding positions of one order."""
    if orders is None:
        orders = [(10, 11, 12)] * len(answers)
    return {
        "lane": lane,
        "asked_run": "r9",
        "state": state,
        "orders": tuple({"row_ids": tuple(order)} for order in orders),
        "answers": tuple(
            {
                "verdict": verdict,
                "outstanding_runs": tuple(f"run{p}" for p in positions),
                "outstanding_positions": tuple(positions),
            }
            for verdict, positions in answers
        ),
    }


def complete(
    outcomes: Sequence[dict[str, Any]],
    planned: int = 1,
    rows: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    return _ask(
        "completion",
        "Completion",
        "complete_lane_admission",
        planned=planned,
        outcomes=tuple(outcomes),
        rows=tuple(rows),
    )
