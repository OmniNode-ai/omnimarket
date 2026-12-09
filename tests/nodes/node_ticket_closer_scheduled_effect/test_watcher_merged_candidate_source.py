# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The second candidate source: merged changes named by the PR watcher state (OMN-25856).

A ticket whose change merged inside the window, whose title ticket is not Done or Canceled and which
has no other open pull request is a candidate, whatever any contract file or host-local report says.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.models.ticket_closer import ModelCloserCandidate
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.watcher_candidate_source import (
    UnionCandidateSource,
    WatcherMergedCandidateSource,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
BODY = "- [ ] AC1: it works -- falsifier: a test\n"


class Tickets:
    def __init__(self, found: dict[str, tuple[str, str]]) -> None:
        self.found = found

    def read(self, ticket_id: str) -> tuple[str, str] | None:
        return self.found.get(ticket_id)


def _state(
    path: Path,
    merges: dict[str, dict[str, str]],
    prs: dict[str, object] | None = None,
) -> Path:
    scope = load_scope_overlay()
    path.write_text(
        json.dumps(
            {
                "schema": scope.watcher_state_schema,
                "repos": {},
                "prs": prs or {},
                "last_tick": "2026-12-09T11:59:00Z",
                "last_full_resync": "2026-12-09T11:30:00Z",
                "merges": merges,
            }
        )
    )
    return path


def _source(path: Path, tickets: Tickets) -> WatcherMergedCandidateSource:
    return WatcherMergedCandidateSource(
        state_path=path,
        scope=load_scope_overlay(),
        clock=lambda: NOW,
        tickets=tickets,
    )


MERGED = {
    "omnimarket#7532": {
        "title": "OMN-23277: refuse a Mac-bound brief (#7532)",
        "merged_at": "2026-12-09T10:00:00Z",
        "sha": "abc123",
    }
}


def test_merged_ticket_not_done_with_no_open_pr_is_a_candidate(tmp_path: Path) -> None:
    source = _source(
        _state(tmp_path / "s.json", MERGED),
        Tickets({"OMN-23277": ("In Progress", BODY)}),
    )
    found = source.candidates(NOW, 10)
    assert found is not None
    assert [c.ticket_id for c in found] == ["OMN-23277"]
    assert found[0].all_prs_merged is True
    assert found[0].runtime_proof is not None
    assert found[0].runtime_proof.change_sha == "abc123"


@pytest.mark.parametrize("state", ["Done", "Canceled"])
def test_done_or_canceled_ticket_is_no_candidate(tmp_path: Path, state: str) -> None:
    source = _source(
        _state(tmp_path / "s.json", MERGED), Tickets({"OMN-23277": (state, BODY)})
    )
    assert source.candidates(NOW, 10) == []


def test_another_open_pr_naming_the_ticket_holds_it(tmp_path: Path) -> None:
    prs = {
        "omnimarket#9": {
            "facts": {
                "state": "OPEN",
                "repo": "omnimarket",
                "number": 9,
                "title": "OMN-23277: follow-up",
                "head_ref": "omn-23277-follow-up",
            }
        }
    }
    source = _source(
        _state(tmp_path / "s.json", MERGED, prs),
        Tickets({"OMN-23277": ("In Progress", BODY)}),
    )
    assert source.candidates(NOW, 10) == []


def test_merge_outside_the_window_is_no_candidate(tmp_path: Path) -> None:
    old = {
        "omnimarket#1": {
            "title": "OMN-23277: old (#1)",
            "merged_at": "2026-11-01T10:00:00Z",
        }
    }
    source = _source(
        _state(tmp_path / "s.json", old), Tickets({"OMN-23277": ("In Progress", BODY)})
    )
    assert source.candidates(NOW, 10) == []


def test_unreadable_state_is_unread_never_an_empty_success(tmp_path: Path) -> None:
    source = _source(tmp_path / "absent.json", Tickets({}))
    assert source.candidates(NOW, 10) is None
    assert source.unread_cause.startswith("watcher_state:")


def test_union_adds_the_watcher_candidates_to_the_contract_source(
    tmp_path: Path,
) -> None:
    watcher = _source(
        _state(tmp_path / "s.json", MERGED),
        Tickets({"OMN-23277": ("In Progress", BODY)}),
    )

    class Empty:
        unread_repositories: tuple[str, ...] = ()

        def candidates(
            self, now: datetime, limit: int
        ) -> list[ModelCloserCandidate] | None:
            return []

    union = UnionCandidateSource(Empty(), watcher)
    found = union.candidates(NOW, 10)
    assert found is not None
    assert [c.ticket_id for c in found] == ["OMN-23277"]


def test_union_is_unread_only_when_both_sources_are_unread(tmp_path: Path) -> None:
    unread = _source(tmp_path / "absent.json", Tickets({}))

    class Down:
        unread_cause = "merge_read:x"

        def candidates(self, now: datetime, limit: int) -> None:
            return None

    union = UnionCandidateSource(Down(), unread)
    assert union.candidates(NOW, 10) is None
