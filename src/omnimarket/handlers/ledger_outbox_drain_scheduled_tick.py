# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger outbox drain, composed here for the scheduled tick.

``run_outbox_drain_tick`` drains the bus outbox of every ledger the overlay names (the main ledgers and each lane-private
ledger its globs match) with the existing drain handler, so a parked row settles without a later append on its ledger path.
An outbox whose oldest parked row is older than the overlay's bound is left alone, files in place, and named in the outcome.
A drain that finds another drain holding the outbox starts none (the drain's own lock). Owning the composition here keeps the
scheduled node from importing another node's private handler package.
"""

from __future__ import annotations

import glob
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from omnimarket.models.overlay_documents.model_ledger_outbox_drain_schedule_overlay import (
    ModelLedgerOutboxDrainScheduleOverlay,
)
from omnimarket.nodes.node_ledger_outbox_drain_effect.handlers.handler_outbox_drain import (
    HandlerOutboxDrain,
    OutboxRequest,
    Sender,
    outbox_pending,
)
from omnimarket.nodes.node_ledger_outbox_drain_effect.models.model_outbox_drain import (
    ModelOutboxDrainRequest,
)


class ModelOutboxDrainTickOutcome(NamedTuple):
    """One scheduled pass: whether it failed and what it did."""

    failed: bool
    detail: str


def ledger_paths(overlay: ModelLedgerOutboxDrainScheduleOverlay) -> list[Path]:
    """The main ledgers, then every lane-private ledger the globs match, each once."""
    seen: dict[str, Path] = {}
    for text in overlay.ledger_paths:
        seen.setdefault(str(Path(text).expanduser()), Path(text).expanduser())
    for pattern in overlay.lane_ledger_globs:
        for match in sorted(glob.glob(str(Path(pattern).expanduser()))):
            seen.setdefault(match, Path(match))
    return list(seen.values())


def _queued_at(item: OutboxRequest) -> datetime | None:
    try:
        return datetime.strptime(item.queued_at, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        )
    except ValueError:
        return None


def oldest_parked_age_s(pending: list[OutboxRequest], now: datetime) -> float:
    """Seconds since the oldest parked row was queued; a file with no readable stamp counts from its mtime."""
    ages: list[float] = []
    for item in pending:
        moment = _queued_at(item)
        if moment is None:
            try:
                moment = datetime.fromtimestamp(item.path.stat().st_mtime, UTC)
            except OSError:
                continue
        ages.append((now - moment).total_seconds())
    return max(ages, default=0.0)


def run_outbox_drain_tick(
    overlay: ModelLedgerOutboxDrainScheduleOverlay,
    *,
    now: datetime,
    sender: Sender | None = None,
) -> ModelOutboxDrainTickOutcome:
    """Drain each named ledger's outbox once; an outbox past the bound is left as it is."""
    handler = HandlerOutboxDrain(sender)
    settled = 0
    waiting: list[str] = []
    gave_up: list[str] = []
    locked: list[str] = []
    for ledger in ledger_paths(overlay):
        pending = outbox_pending(ledger)
        if not pending:
            continue
        if oldest_parked_age_s(pending, now) > overlay.give_up_after_seconds:
            gave_up.append(f"{ledger.name}={len(pending)}")
            continue
        result = handler.handle(
            ModelOutboxDrainRequest(
                ledger_path=str(ledger),
                limit=overlay.limit,
                publisher_argv=overlay.publisher_argv,
                lane=overlay.lane,
                host=overlay.host,
                now=now,
            )
        )
        settled += result.replayed
        if result.stopped == "another drain holds the outbox":
            locked.append(ledger.name)
        if result.remaining:
            waiting.append(f"{ledger.name}={result.remaining}")
    detail = (
        f"settled={settled} waiting=[{','.join(waiting)}] "
        f"locked=[{','.join(locked)}] gave_up=[{','.join(gave_up)}]"
    )
    return ModelOutboxDrainTickOutcome(failed=bool(gave_up), detail=detail)


__all__: list[str] = [
    "ModelOutboxDrainTickOutcome",
    "Sender",
    "ledger_paths",
    "oldest_parked_age_s",
    "run_outbox_drain_tick",
]
