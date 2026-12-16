# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every open draft is classified stale or live by a measured rule (OMN-25668).

Modelled on tests/nodes/node_green_draft_clock_compute: a recorded watcher snapshot with one stale
draft, one live draft and one non-draft goes through the handler; the stale one is closed with its
measured reason, the live one is marked ready, the non-draft is untouched.
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta
from typing import cast

NODE = "omnimarket.nodes.node_draft_pr_triage_effect"
handler = importlib.import_module(f"{NODE}.handler")
models = importlib.import_module(f"{NODE}.models")
NOW = datetime(2026, 12, 16, 1, 0, tzinfo=UTC)


def stamp(hours: float) -> str:
    return (NOW - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def record(number: int, draft: bool, updated_hours: float) -> dict[str, object]:
    return {
        "facts": {
            "draft": draft,
            "state": "OPEN",
            "number": number,
            "repo": "omnimarket",
            "head_sha": f"{number:040d}",
            "updated_at": stamp(updated_hours),
        },
        "first_seen": stamp(updated_hours + 1),
    }


SNAPSHOT = {
    "omnimarket#1": record(1, True, 200),  # old head, no ledger row, no lane
    "omnimarket#2": record(2, True, 200),  # old head but a live lane holds it
    "omnimarket#3": record(3, False, 200),  # not a draft
}


class Writer:
    def __init__(self) -> None:
        self.closed: list[tuple[str, str]] = []
        self.readied: list[str] = []

    def close(self, key: str, reason: str) -> None:
        self.closed.append((key, reason))

    def ready(self, key: str) -> None:
        self.readied.append(key)


def run(writer: Writer, **over: object) -> object:
    request = models.ModelDraftPrTriageRequest(
        prs=over.get("prs", SNAPSHOT),
        now=NOW,
        ledger_last_row=over.get("ledger_last_row", {}),
        live_lane_keys=over.get("live_lane_keys", frozenset({"omnimarket#2"})),
        writer=writer,
    )
    return handler.HandlerDraftPrTriage().handle(request)


def test_stale_closed_live_marked_ready_non_draft_untouched() -> None:
    writer = Writer()
    result = run(writer)
    assert [key for key, _ in writer.closed] == ["omnimarket#1"]
    assert "head age" in writer.closed[0][1]
    assert writer.readied == ["omnimarket#2"]
    assert result.verdicts["omnimarket#1"] == "stale"
    assert result.verdicts["omnimarket#2"] == "live"
    assert "omnimarket#3" not in result.verdicts


def test_a_recent_ledger_row_on_the_pr_makes_an_old_draft_live() -> None:
    writer = Writer()
    run(writer, ledger_last_row={"omnimarket#1": stamp(2)})
    assert writer.closed == []
    assert sorted(writer.readied) == ["omnimarket#1", "omnimarket#2"]


def test_a_young_head_is_live_even_without_lane_or_row() -> None:
    writer = Writer()
    run(writer, prs={"omnimarket#4": record(4, True, 1)}, live_lane_keys=frozenset())
    assert writer.closed == []
    assert writer.readied == ["omnimarket#4"]


def test_a_draft_with_an_unreadable_head_age_is_live_never_closed() -> None:
    writer = Writer()
    broken = record(5, True, 500)
    broken["facts"] = {**cast("dict[str, object]", broken["facts"]), "updated_at": ""}
    run(writer, prs={"omnimarket#5": broken}, live_lane_keys=frozenset())
    assert writer.closed == []
