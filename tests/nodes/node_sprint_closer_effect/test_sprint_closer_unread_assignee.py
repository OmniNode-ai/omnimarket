# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ticket whose assignee is not read is never set Done (OMN-28224).

The ticket write node answers ``assignee=""`` both for no assignee and for one it could not read.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCloserAction,
    EnumCloserVerdict,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    Linear,
    one_criterion,
    passing,
    run_closer,
)

pytestmark = pytest.mark.unit


def test_unread_assignee_gets_evidence_comment_and_no_state_change(
    tmp_path: Path,
) -> None:
    tracker = Linear(one_criterion(), assignee="")
    outcome = run_closer(tracker, passing(), tmp_path)
    assert outcome.verdict is EnumCloserVerdict.CLOSE
    assert outcome.action is EnumCloserAction.COMMENT_EVIDENCE
    assert outcome.state_set is None
    assert tracker.writes == ["comment"]
    assert tracker.state == "In Review"
    assert "No assignee was read for this ticket" in tracker.comments[0]
    assert "Set Done:" not in tracker.comments[0]


def test_read_owner_assignee_is_set_done(tmp_path: Path) -> None:
    tracker = Linear(one_criterion())
    outcome = run_closer(tracker, passing(), tmp_path)
    assert outcome.action is EnumCloserAction.SET_DONE
    assert tracker.state == "Done"
