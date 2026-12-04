# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Private routing evidence for the Claude Code prompt hook."""

from __future__ import annotations

import hashlib
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from typing import Literal, TypedDict
from uuid import uuid4

from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.projection.sqlite_database import (
    SqliteDatabaseAdapter,
    default_evidence_db_path,
)

Route = Literal["delegated", "claude"]
Outcome = Literal["answered", "declined", "returned_to_claude"]


def record_routing_decision(
    *,
    session_id: str,
    prompt: str,
    route: Route,
    reason_code: str,
    rule: str,
    model: str | None = None,
    run_id: str | None = None,
    outcome: Outcome | None = None,
) -> None:
    """Append one decision. Pass classifier codes for reason and rule, never matched text."""
    SqliteDatabaseAdapter(default_evidence_db_path()).upsert(
        "hook_routing_decisions",
        "decision_id",
        {
            "decision_id": str(uuid4()),
            "recorded_at": datetime.now(UTC),
            "session_sha256": hashlib.sha256(
                session_id.encode("utf-8", "surrogatepass")
            ).hexdigest(),
            "route": route,
            "reason_code": reason_code,
            "rule": rule,
            "prompt_length": len(prompt),
            "prompt_sha256": hashlib.sha256(
                prompt.encode("utf-8", "surrogatepass")
            ).hexdigest(),
            "model": model,
            "run_id": run_id,
            "outcome": outcome,
        },
    )


class RoutingCounts(TypedDict):
    by_route: dict[str, int]
    by_reason: dict[str, int]
    by_rule: dict[str, int]
    by_outcome: dict[str, int]
    misroute_candidates: int


def routing_counts() -> RoutingCounts:
    """Count one snapshot. A new or pre-routing store has no decisions."""
    by_route: Counter[str] = Counter()
    by_reason: Counter[str] = Counter()
    by_rule: Counter[str] = Counter()
    by_outcome: Counter[str] = Counter()
    path = default_evidence_db_path()
    if path.exists():
        with closing(connect_existing_for_read(path)) as conn:
            if conn.execute("PRAGMA table_info(hook_routing_decisions)").fetchone():
                for route, reason, rule, outcome, count in conn.execute(
                    "SELECT route, reason_code, rule, outcome, COUNT(*) FROM hook_routing_decisions "
                    "GROUP BY route, reason_code, rule, outcome"
                ):
                    by_route[route] += count
                    by_reason[reason] += count
                    by_rule[rule] += count
                    if outcome is not None:
                        by_outcome[outcome] += count
    return {
        "by_route": dict(by_route),
        "by_reason": dict(by_reason),
        "by_rule": dict(by_rule),
        "by_outcome": dict(by_outcome),
        "misroute_candidates": by_outcome["declined"]
        + by_outcome["returned_to_claude"],
    }
