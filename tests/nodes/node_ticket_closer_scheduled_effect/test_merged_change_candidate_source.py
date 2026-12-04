# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The merged-change candidate source reads the watcher's merges, not lane text (OMN-26878)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.merged_change_candidate_source import (
    MergedChangeCandidateSource,
    merged_tickets,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
SINCE = datetime(2026, 12, 3, 0, 0, tzinfo=UTC)
BODY = "- [ ] AC1: it works -- falsifier: a test\n"


class Tickets:
    def __init__(self, found: dict[str, tuple[str, str]]) -> None:
        self.found = found

    def read(self, ticket_id: str) -> tuple[str, str] | None:
        return self.found.get(ticket_id)


class OpenPrs:
    def __init__(self, open_ids: frozenset[str] = frozenset()) -> None:
        self.open_ids = open_ids

    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str] | None:
        return ticket_ids & self.open_ids


def merge(n: int, title: str, at: str, repo: str = "omnimarket") -> dict[str, object]:
    return {
        "repo": repo,
        "number": n,
        "title": title,
        "merge_sha": f"{n:040x}",
        "merged_at": at,
    }


def source(
    tmp_path: Path,
    merges: dict[str, object],
    tickets: dict[str, tuple[str, str]],
    open_ids: frozenset[str] = frozenset(),
) -> MergedChangeCandidateSource:
    scope = load_scope_overlay()
    stamp = NOW.isoformat().replace("+00:00", "Z")
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps(
            {
                "schema": scope.watcher_state_schema,
                "repos": {},
                "prs": {},
                "last_tick": stamp,
                "last_full_resync": stamp,
                "merges": merges,
            }
        ),
        encoding="utf-8",
    )
    return MergedChangeCandidateSource(
        state_path=path,
        home=tmp_path,
        scope=scope,
        clock=lambda: NOW,
        since=SINCE,
        tickets=Tickets(tickets),
        open_prs=OpenPrs(open_ids),
        eligible_states=frozenset(scope.eligible_states),
    )


def eligible_state() -> str:
    return sorted(load_scope_overlay().eligible_states)[0]


def test_merged_after_lane_end_is_listed_from_watcher_merges(tmp_path: Path) -> None:
    merges = {
        "omnimarket#1": merge(1, "OMN-26864: a change (#1)", "2026-12-03T10:00:00Z"),
        "omnimarket#2": merge(2, "OMN-26864: follow-up (#2)", "2026-12-03T12:00:00Z"),
        "omnimarket#3": merge(3, "no ticket here", "2026-12-03T12:00:00Z"),
        "omnimarket#4": merge(4, "OMN-1: too old", "2026-12-02T12:00:00Z"),
    }
    got = source(
        tmp_path,
        merges,
        {"OMN-26864": (eligible_state(), BODY), "OMN-1": (eligible_state(), BODY)},
    ).candidates(NOW, 10)
    assert got is not None
    assert [c.ticket_id for c in got] == ["OMN-26864"]
    assert got[0].runtime_proof is not None
    assert got[0].runtime_proof.change_sha == f"{2:040x}"


def test_dedupe_keeps_newest_merge() -> None:
    merges = {
        "a": merge(1, "OMN-5: x", "2026-12-03T10:00:00Z"),
        "b": merge(2, "OMN-5: y", "2026-12-03T11:00:00Z"),
    }
    assert merged_tickets(merges, SINCE) == {"OMN-5": ("omnimarket", f"{2:040x}")}


def test_control_open_pr_and_done_ticket_are_dropped(tmp_path: Path) -> None:
    merges = {
        "a": merge(1, "OMN-5: x", "2026-12-03T10:00:00Z"),
        "b": merge(2, "OMN-6: y", "2026-12-03T10:00:00Z"),
    }
    got = source(
        tmp_path,
        merges,
        {"OMN-5": (eligible_state(), BODY), "OMN-6": ("Done", BODY)},
        open_ids=frozenset({"OMN-5"}),
    ).candidates(NOW, 10)
    assert got == []


def test_error_unreadable_state_is_unread_not_empty(tmp_path: Path) -> None:
    src = source(tmp_path, {}, {})
    (tmp_path / "state.json").write_text("{", encoding="utf-8")
    assert src.candidates(NOW, 10) is None
    assert src.unread_cause


def test_lane_text_is_not_a_source(tmp_path: Path) -> None:
    # A ticket named only outside the merges (lane text) is never offered.
    got = source(tmp_path, {}, {"OMN-77": (eligible_state(), BODY)}).candidates(NOW, 10)
    assert got == []
