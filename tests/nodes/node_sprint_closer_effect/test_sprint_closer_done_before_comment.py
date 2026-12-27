# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The state changes first and is read back as Done, and only then one comment says so (OMN-28224)."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_sprint_closer_effect.closer_seam import (
    Linear,
    one_criterion,
    passing,
    run_closer,
)

pytestmark = pytest.mark.unit


def test_state_changes_before_the_one_comment(tmp_path: Path) -> None:
    tracker = Linear(one_criterion())
    outcome = run_closer(tracker, passing(), tmp_path)
    assert tracker.writes == ["transition", "comment"]
    assert outcome.commented
    assert "Set Done:" in tracker.comments[0]


def test_an_applied_done_is_in_the_ticket_history(tmp_path: Path) -> None:
    tracker = Linear(one_criterion())
    run_closer(tracker, passing(), tmp_path)
    assert [(t.from_state, t.to_state) for t in tracker.history] == [
        ("In Review", "Done")
    ]
    assert tracker.writes == ["transition", "comment"]


def test_refused_change_leaves_no_done_comment_on_this_run_or_the_next(
    tmp_path: Path,
) -> None:
    tracker = Linear(one_criterion(), refuse=True)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="done_write_refused"):
            run_closer(tracker, passing(), tmp_path)
    assert tracker.comments == []
    assert "comment" not in tracker.writes


def test_change_not_read_back_as_done_leaves_no_done_comment(tmp_path: Path) -> None:
    tracker = Linear(one_criterion(), ignore=True)
    for _ in range(2):
        outcome = run_closer(tracker, passing(), tmp_path)
        assert outcome.state_set is None
        assert not outcome.commented
        assert outcome.error is not None
        assert "did not read back as Done" in outcome.error
    assert tracker.comments == []
