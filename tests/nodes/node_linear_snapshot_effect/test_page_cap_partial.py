# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A large workspace never fails the whole snapshot: a read at its page limit is a typed partial snapshot.

The recorded failure: ``SnapshotReadError: the read still had a next page after 60 pages of 100`` ended the
run with no file, so the lab fill read no tickets. The full read is now a partial snapshot marked ``partial``
with the pages read and the reason; the incremental read is bounded to open states or the subject's own issues,
and one that still reaches its limit falls back to a full read.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_linear_snapshot_effect.handlers.handler_linear_snapshot import (
    HandlerLinearSnapshot,
    build_changes_query,
)
from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshotRequest,
    ModelLinearSnapshotResult,
)
from tests.nodes.node_linear_snapshot_effect.test_snapshot_json_shape import (
    VIEWER,
    Pages,
)
from tests.nodes.node_linear_snapshot_effect.test_snapshot_json_shape import (
    node as bare_node,
)

PARTS = {
    "attachments": {"pageInfo": {"hasNextPage": False}, "nodes": []},
    "children": {"pageInfo": {"hasNextPage": False}, "nodes": []},
}


def node(n: int, **over: Any) -> dict[str, Any]:
    return bare_node(n, **{**PARTS, **over})


T0 = datetime(2026, 11, 8, 7, 5, 0, tzinfo=UTC)


def run(
    tmp_path: Path, post: Any, at: datetime = T0, **req: Any
) -> ModelLinearSnapshotResult:
    return HandlerLinearSnapshot(post, now=lambda: at).handle(
        ModelLinearSnapshotRequest(out_dir=str(tmp_path), date="2026-11-08", **req)
    )


def test_page_cap_partial_full_read_keeps_the_pages_read(tmp_path: Path) -> None:
    result = run(tmp_path, Pages([node(1)], [node(2)], [node(3)]), max_pages=2)
    assert result.status == "partial"
    assert (result.issue_count, result.pages_read) == (2, 2)
    assert "next page after 2 pages" in result.reason
    doc = json.loads((tmp_path / "linear-2026-11-08.json").read_text("utf-8"))
    assert [i["id"] for i in doc["issues"]] == ["OMN-1", "OMN-2"]
    state = json.loads((tmp_path / "linear-snapshot-state.json").read_text("utf-8"))
    assert state["last_attempt_status"] == "partial"


def test_page_cap_partial_is_never_the_base_of_an_incremental_read(
    tmp_path: Path,
) -> None:
    run(tmp_path, Pages([node(1)], [node(2)], [node(3)]), max_pages=2)
    complete = run(
        tmp_path, Pages([node(1), node(2), node(3)]), at=T0 + timedelta(hours=1)
    )
    assert (complete.status, complete.mode, complete.issue_count) == (
        "written",
        "full",
        3,
    )


def test_page_cap_partial_a_read_within_the_limit_is_written_not_partial(
    tmp_path: Path,
) -> None:
    result = run(tmp_path, Pages([node(1)], [node(2)]), max_pages=2)
    assert (result.status, result.pages_read) == ("written", 2)


def test_page_cap_partial_default_limit_is_larger_than_the_failed_sixty() -> None:
    assert ModelLinearSnapshotRequest(out_dir="x").max_pages >= 400


def test_page_cap_partial_incremental_at_its_limit_falls_back_to_a_full_read(
    tmp_path: Path,
) -> None:
    run(tmp_path, Pages([node(1), node(2)]))
    calls: list[str] = []

    def post(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        calls.append("changes" if "since" in variables else "full")
        if "since" in variables:
            return {
                "viewer": {"id": VIEWER},
                "issues": {
                    "pageInfo": {"hasNextPage": True, "endCursor": "c"},
                    "nodes": [node(9, assignee={"id": "other"}, archivedAt=None)],
                },
            }
        return {
            "viewer": {"id": VIEWER},
            "issues": {
                "pageInfo": {"hasNextPage": False, "endCursor": None},
                "nodes": [node(1), node(2), node(3)],
            },
        }

    result = run(tmp_path, post, at=T0 + timedelta(hours=1), max_pages=1)
    assert calls == ["changes", "full"]
    assert (result.status, result.mode, result.issue_count) == ("written", "full", 3)


def test_page_cap_partial_changes_read_is_bounded_to_open_states_or_the_subject() -> (
    None
):
    query = build_changes_query()
    assert "or:" in query
    assert "isMe" in query
    assert 'nin: ["completed", "canceled"]' in query
