# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A line whose pr cell is ``-`` is refused at intake while its ticket has an open operator change in its repository."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    split_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    intake_problems,
    watcher_open_changes_reader,
)

pytestmark = pytest.mark.unit

FIX = "put omnimarket#8215 in the pr cell and add continues-pr=omnimarket#8215"


def _open(ticket: str, repo: str) -> tuple[str, ...]:
    return ("omnimarket#8215",) if (ticket, repo) == ("OMN-9", "omnimarket") else ()


def _problems(brief: str, pr: str = "-", ticket: str = "OMN-9") -> tuple[str, ...]:
    return intake_problems(ticket, pr, brief, repo="omnimarket", open_changes=_open)


def test_intake_refuses_missing_pr_cell() -> None:
    (problem,) = _problems("kind: analysis\nfix it")
    assert "omnimarket#8215" in problem
    assert FIX in problem


@pytest.mark.parametrize("token", ["cites-pr", "continues-pr", "supersedes-pr"])
def test_intake_passes_a_line_naming_the_change(token: str) -> None:
    pr = "omnimarket#8215" if token == "continues-pr" else "-"
    assert _problems(f"kind: analysis\nfix it\n{token}=omnimarket#8215", pr=pr) == ()


def test_intake_passes_a_ticket_with_no_open_change() -> None:
    assert _problems("kind: analysis\nfix it", ticket="OMN-10") == ()


def test_intake_passes_a_line_with_a_pr_cell() -> None:
    assert _problems("kind: analysis\nfix it", pr="omnimarket#8215") == ()


def test_intake_without_a_reader_refuses_nothing() -> None:
    assert (
        intake_problems("OMN-9", "-", "kind: analysis\nfix it", repo="omnimarket") == ()
    )


def test_queue_load_refuses_before_a_lane_is_built() -> None:
    row = "\t".join(
        ["lane-a", "OMN-9", "omnimarket", "-", "-", "kind: analysis\nfix it", "sonnet"]
    )
    lines, refused = split_lines(row, None, open_changes=_open)
    assert lines == {}
    assert FIX in refused[0].reason


def _snapshot(tmp_path: Path, **pr: object) -> dict[str, str]:
    facts = {
        "state": "OPEN",
        "author": "op",
        "repo": "omnimarket",
        "title": "OMN-9: the thing",
        "head_ref": "omn-9-thing",
    } | pr
    path = tmp_path / "state.json"
    path.write_text(
        json.dumps({"operator": "op", "prs": {"omnimarket#8215": {"facts": facts}}})
    )
    return {"ONEX_PR_WATCHER_STATE": str(path)}


def test_reader_names_the_open_operator_change(tmp_path: Path) -> None:
    reader = watcher_open_changes_reader(_snapshot(tmp_path))
    assert reader("OMN-9", "omnimarket") == ("omnimarket#8215",)
    assert reader("OMN-9", "other") == ()
    assert reader("OMN-90", "omnimarket") == ()


@pytest.mark.parametrize(
    "override", [{"state": "MERGED"}, {"author": "someone"}, {"state": "CLOSED"}]
)
def test_reader_skips_changes_that_are_not_open_operator_changes(
    tmp_path: Path, override: dict[str, object]
) -> None:
    reader = watcher_open_changes_reader(_snapshot(tmp_path, **override))
    assert reader("OMN-9", "omnimarket") == ()


def test_unreadable_snapshot_refuses_nothing(tmp_path: Path) -> None:
    assert watcher_open_changes_reader({})("OMN-9", "omnimarket") == ()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    reader = watcher_open_changes_reader({"ONEX_PR_WATCHER_STATE": str(bad)})
    assert reader("OMN-9", "omnimarket") == ()
