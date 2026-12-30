"""Classify every open draft stale or live by a measured rule and act on it (OMN-25668).

RULING 2026-11-18T19:22:52Z: a draft is stale only when all three measurements say so, each read from
the watcher state or the ledger and never guessed:

1. head age: hours since the PR's last update (the head moved) exceeds ``stale_after_hours``;
2. last ledger row on the PR or its ticket is older than ``stale_after_hours`` (or there is none);
3. no live lane holds the PR.

A draft with an unreadable head age is live: the rule cannot measure it, so it never closes it.
Stale drafts are closed with the measured reason; live drafts are marked ready so CI judges them.
Non-drafts and closed PRs are not touched.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from .models import ModelDraftPrTriageRequest, ModelDraftPrTriageResult


def _parse(stamp: Any) -> datetime | None:
    if not isinstance(stamp, str) or not stamp:
        return None
    try:
        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo is not None else None


def _hours(now: datetime, stamp: Any) -> float | None:
    at = _parse(stamp)
    return None if at is None else (now - at).total_seconds() / 3600.0


def classify(
    key: str, record: Mapping[str, Any], request: ModelDraftPrTriageRequest
) -> tuple[str, str]:
    limit = request.stale_after_hours
    age = _hours(request.now, (record.get("facts") or {}).get("updated_at"))
    if age is None:
        return "live", "head age unreadable"
    if age <= limit:
        return "live", f"head age {age:.1f}h within {limit:g}h"
    if key in request.live_lane_keys:
        return "live", f"head age {age:.1f}h but a live lane holds it"
    row_age = _hours(request.now, request.ledger_last_row.get(key))
    if row_age is not None and row_age <= limit:
        return "live", f"head age {age:.1f}h but a ledger row is {row_age:.1f}h old"
    row = "no ledger row" if row_age is None else f"last ledger row {row_age:.1f}h ago"
    return "stale", f"head age {age:.1f}h over {limit:g}h, {row}, no live lane"


class HandlerDraftPrTriage:
    def handle(self, request: ModelDraftPrTriageRequest) -> ModelDraftPrTriageResult:
        verdicts: dict[str, str] = {}
        reasons: dict[str, str] = {}
        for key, record in request.prs.items():
            facts = record.get("facts") if isinstance(record, Mapping) else None
            if not isinstance(facts, Mapping) or not facts.get("draft"):
                continue
            if str(facts.get("state", "OPEN")).upper() != "OPEN":
                continue
            verdict, reason = classify(key, record, request)
            verdicts[key], reasons[key] = verdict, reason
            if verdict == "stale":
                request.writer.close(key, reason)
            else:
                request.writer.ready(key)
        return ModelDraftPrTriageResult(verdicts=verdicts, reasons=reasons)
