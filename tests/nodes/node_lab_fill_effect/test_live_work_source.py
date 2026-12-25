# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill reads its work from live state in goal order, never from a stored list.

The approved-work list the fill read was deleted by a repository retirement and nothing replaced it, so every pass
refused. The fill now reads three declared sources in this order: the integration ledger's NOT RUNNING lines, the
red pull requests of the PR watcher's state, and the open tickets of the Linear snapshot. A source that is declared and
absent, stale or unreadable refuses the pass with the source named; it never becomes an empty pass.

The ledger fixture is five recorded lines of the integration ledger (a copy taken 2026-11-12); the watcher record is the
recorded record of a red pull request. Neither holds a secret.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_work_sources import (
    ModelLabFillProjectionSource,
    ModelLabFillWatcherSource,
    ModelLabFillWorkSource,
    ModelLabFillWorkSources,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_live_work import (
    LiveWorkRows,
    LiveWorkSourceError,
    read_goal_tickets,
    read_live_work,
    read_red_prs,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures" / "live_work"
NOW = 1_795_000_000.0  # fixed epoch seconds; each file's mtime is set against it
BOUND_S = 3600

# A recorded watcher record of a red pull request (facts and CI verdict as the watcher writes them).
RED_PR_FACTS = {
    "author": "operator-login",
    "draft": False,
    "head_ref": "omn-24419-lab-fill-refusals-name-their-input",
    "head_sha": "0d65d44ab7d1f6501d6680177e2b8cab1535660b",
    "labels": [],
    "number": 6564,
    "repo": "omnimarket",
    "state": "OPEN",
    "title": "OMN-24419: name the missing overlay and file in lab-fill refusal lines",
    "updated_at": "2026-11-21T19:22:30Z",
}


def _stamp(epoch: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def watcher_source(
    tmp_path: Path, *, verdict: str = "RED", tick_age_s: float = 60
) -> ModelLabFillWatcherSource:
    path = tmp_path / "watcher-state.json"
    state: dict[str, Any] = {
        "schema": 1,
        "operator": "operator-login",
        "repos": ["omnimarket"],
        "last_tick": _stamp(NOW - tick_age_s),
        "last_full_resync": _stamp(NOW - 600),
        "prs": {
            "omnimarket#6564": {
                "facts": RED_PR_FACTS,
                "ci": {"verdict": verdict, "sha": RED_PR_FACTS["head_sha"]},
                "queued": False,
            },
            "omnimarket#6565": {
                "facts": {
                    **RED_PR_FACTS,
                    "number": 6565,
                    "title": "OMN-24500: a green change",
                    "head_sha": "a" * 40,
                },
                "ci": {"verdict": "GREEN", "sha": "a" * 40},
                "queued": False,
            },
        },
    }
    path.write_text(json.dumps(state), encoding="utf-8")
    return ModelLabFillWatcherSource(
        path=str(path), max_tick_age_seconds=300, max_resync_age_seconds=3600
    )


def tickets_source(
    tmp_path: Path, *, age_s: float = 60, status_type: str = "started"
) -> ModelLabFillWorkSource:
    path = tmp_path / "linear-snapshot.json"
    issue = {
        "id": "OMN-9001",
        "title": "The lab fill finds its work",
        "status": "In Progress",
        "statusType": status_type,
        "assignee": "operator-id",
        "updatedAt": "2026-11-22T14:00:00Z",
    }
    path.write_text(
        json.dumps({"operator": "operator-id", "issues": [issue]}), encoding="utf-8"
    )
    os.utime(path, (NOW - age_s, NOW - age_s))
    return ModelLabFillWorkSource(path=str(path), max_age_seconds=BOUND_S)


def test_a_red_goal_pull_request_becomes_a_row_and_a_green_one_does_not(
    tmp_path: Path,
) -> None:
    read = read_red_prs(watcher_source(tmp_path), ("omnimarket",), now=NOW)
    assert read.source == "pr-watcher"
    assert [(r["ticket"], r["pr"], r["kind"]) for r in read.rows] == [
        ("OMN-24419", "omnimarket#6564", "pr-red")
    ]


def test_a_red_pull_request_starts_from_its_head_branch(tmp_path: Path) -> None:
    read = read_red_prs(watcher_source(tmp_path), ("omnimarket",), now=NOW)
    assert [r["ref"] for r in read.rows] == [RED_PR_FACTS["head_ref"]]


def _watched_for(tmp_path: Path, operator: str) -> ModelLabFillWatcherSource:
    source = watcher_source(tmp_path)
    state = json.loads(Path(source.path).read_text())
    state["operator"] = operator
    Path(source.path).write_text(json.dumps(state))
    return source


def test_a_red_pull_request_of_another_author_is_never_work(tmp_path: Path) -> None:
    source = _watched_for(tmp_path, "another-login")
    read = read_red_prs(source, ("omnimarket",), now=NOW)
    assert read.rows == ()
    assert read.skipped == {"other-author": 1}


def test_a_watcher_state_that_names_no_operator_refuses(tmp_path: Path) -> None:
    with pytest.raises(LiveWorkSourceError):
        read_red_prs(_watched_for(tmp_path, ""), ("omnimarket",), now=NOW)


def test_a_pull_request_outside_the_goal_repositories_is_not_work(
    tmp_path: Path,
) -> None:
    read = read_red_prs(watcher_source(tmp_path), ("omnibase_infra",), now=NOW)
    assert read.rows == ()


def test_an_absent_watcher_state_refuses_with_the_source_named(tmp_path: Path) -> None:
    source = ModelLabFillWatcherSource(
        path=str(tmp_path / "absent.json"),
        max_tick_age_seconds=300,
        max_resync_age_seconds=3600,
    )
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_red_prs(source, ("omnimarket",), now=NOW)
    assert refusal.value.source == "pr-watcher"


def test_a_stale_watcher_state_refuses(tmp_path: Path) -> None:
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_red_prs(watcher_source(tmp_path, tick_age_s=900), ("omnimarket",), now=NOW)
    assert refusal.value.source == "pr-watcher"


def test_an_open_goal_ticket_becomes_a_row_and_a_closed_one_does_not(
    tmp_path: Path,
) -> None:
    read = read_goal_tickets(tickets_source(tmp_path), now=NOW)
    assert read.source == "goal-tickets"
    assert [(r["ticket"], r["kind"]) for r in read.rows] == [("OMN-9001", "ticket")]
    closed = read_goal_tickets(
        tickets_source(tmp_path, status_type="completed"), now=NOW
    )
    assert closed.rows == ()


def test_a_goal_ticket_snapshot_older_than_its_bound_refuses(tmp_path: Path) -> None:
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_goal_tickets(tickets_source(tmp_path, age_s=BOUND_S + 1), now=NOW)
    assert refusal.value.source == "goal-tickets"


def test_the_sources_are_read_in_goal_order(tmp_path: Path) -> None:
    sources = ModelLabFillWorkSources(
        integration_rows=ModelLabFillProjectionSource(
            topic="onex.snapshot.projection.floor-integration-rows.v1",  # onex-topic-allow: test fixture
            max_age_seconds=BOUND_S,
            read_window_s=1.0,
        ),
        pr_watcher=watcher_source(tmp_path),
        goal_tickets=tickets_source(tmp_path),
    )
    row = {
        "key": "omnimarket#5",
        "repository": "omnimarket",
        "number": 5,
        "title": "OMN-22528: a merged change",
        "merged_at": "2026-12-09T10:00:00+00:00",
        "state": "not_running",
        "step": "install the unit",
        "as_of": _stamp(NOW - 60),
    }
    reads = read_live_work(
        sources,
        ("omnimarket", "process_repo"),
        now=NOW,
        integration_publications=[json.dumps({"row": row}).encode("utf-8")],
    )
    assert [r.source for r in reads] == [
        "integration-rows",
        "pr-watcher",
        "goal-tickets",
    ]
    rows = [row for read in reads for row in read.rows]
    # one row per ticket: a ticket two sources name keeps its first, higher-goal row
    assert len({r["id"] for r in rows}) == len(rows)
    assert [r["kind"] for r in rows][:1] == ["wiring"]


def test_one_unreadable_declared_source_refuses_the_whole_read(tmp_path: Path) -> None:
    sources = ModelLabFillWorkSources(
        integration_rows=None,
        pr_watcher=ModelLabFillWatcherSource(
            path=str(tmp_path / "absent.json"),
            max_tick_age_seconds=300,
            max_resync_age_seconds=3600,
        ),
        goal_tickets=None,
    )
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_live_work(sources, ("omnimarket",), now=NOW)
    assert refusal.value.source == "pr-watcher"


def test_a_declaration_with_no_source_is_refused() -> None:
    with pytest.raises(ValueError, match="at least one"):
        ModelLabFillWorkSources(
            integration_rows=None, pr_watcher=None, goal_tickets=None
        )


def test_the_rows_port_answers_depth_list_and_one_row_by_id(tmp_path: Path) -> None:
    read = read_red_prs(watcher_source(tmp_path), ("omnimarket",), now=NOW)
    port = LiveWorkRows(read.rows)
    assert port.depth("ignored") == 1
    assert [r["id"] for r in port.list_rows("ignored")] == [read.rows[0]["id"]]
    assert port.row("ignored", str(read.rows[0]["id"]))["ticket"] == "OMN-24419"
    with pytest.raises(Exception, match="missing or duplicate"):
        port.row("ignored", "no-such-row")


def test_a_declared_directory_reads_its_newest_dated_snapshot(tmp_path: Path) -> None:
    directory = tmp_path / "linear"
    directory.mkdir()
    # The names node_linear_snapshot_effect writes (OMN-19998): linear-<date>.json, with a text view beside it.
    older = directory / "linear-2026-11-20.json"
    newer = directory / "linear-2026-11-22.json"
    text_view = directory / "linear-2026-11-22.txt"
    state = directory / "linear-snapshot-state.json"
    for path, ticket in ((older, "OMN-1"), (newer, "OMN-2")):
        path.write_text(
            json.dumps(
                {
                    "operator": "operator-id",
                    "issues": [{"id": ticket, "title": "t", "statusType": "started"}],
                }
            ),
            encoding="utf-8",
        )
    state.write_text("{}", encoding="utf-8")
    text_view.write_text("not the snapshot", encoding="utf-8")
    os.utime(text_view, (NOW, NOW))
    os.utime(older, (NOW - 500, NOW - 500))
    os.utime(newer, (NOW - 60, NOW - 60))
    os.utime(
        state, (NOW, NOW)
    )  # the state file is newer than both and is not a snapshot
    read = read_goal_tickets(
        ModelLabFillWorkSource(path=str(directory), max_age_seconds=BOUND_S), now=NOW
    )
    assert [r["ticket"] for r in read.rows] == ["OMN-2"]


def test_an_empty_snapshot_directory_refuses(tmp_path: Path) -> None:
    with pytest.raises(LiveWorkSourceError) as refusal:
        read_goal_tickets(
            ModelLabFillWorkSource(path=str(tmp_path), max_age_seconds=BOUND_S),
            now=NOW,
        )
    assert refusal.value.source == "goal-tickets"
