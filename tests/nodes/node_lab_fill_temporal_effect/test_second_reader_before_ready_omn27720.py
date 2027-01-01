# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A queued job leaves its change a draft: a second reader accepts it and only the orchestrator marks it ready.

The sprint-line test runs ``main``, the fill CronJob's own entry, and reads the launch text of the line it stored.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.rsd_version import contract_default_settings
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    asked,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderRow,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers import handler_floor_backfill
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_floor_backfill import (
    ModelFloorKeptOff,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue, _Lab

pytestmark = pytest.mark.unit

SPLIT_ON = contract_default_settings().model_copy(update={"split_enabled": True})

#: What every launched job is told, one sentence part per rule.
RULES = (
    "a change of this job is a draft (pr-create --draft) and stays one",
    "A second reader who wrote none of the change accepts it first",
    "ONLY the orchestrator marks a change ready",
    "no line marks a change ready or hands one off with needs=land itself",
    "even where a step of this brief or of the runner says to hand off",
    "While no second reader has accepted the head of a draft you finished",
    "end outcome=done with an end row that carries",
    "pr=<repo>#<n> and head=<sha> cells",
)


def _missing(text: str) -> list[str]:
    return [rule for rule in RULES if rule not in text]


def _text(brief: str, ticket: str = "OMN-9001") -> str:
    line = lane_queue.ModelLaneQueueLine(
        lane="q-a",
        ticket=ticket,
        repo="omnimarket",
        host="lab",
        pr="-",
        brief=brief,
    )
    return lane_queue.task_text(
        line, placed=datetime(2026, 12, 30, tzinfo=UTC), rsd=SPLIT_ON
    )


def test_a_sprint_line_s_launch_text_leaves_the_ready_mark_to_the_orchestrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        handler_floor_backfill,
        "load_store_setting",
        lambda *_args, **_kwargs: ModelFloorKeptOff(),
    )
    lab = _Lab(tmp_path, [_issue(9001)])
    assert lab.run(deliver=False) == 0
    line = lane_queue.parse_line(lab.queue.document("q-sprint-omn-9001") or "")

    text = lane_queue.task_text(line, rsd=SPLIT_ON)

    assert _missing(text) == []
    assert "rsd-version: 2" in text
    assert "On READY hand off" not in text
    assert "hand off too" not in text


@pytest.mark.parametrize(
    ("brief", "ticket"),
    [
        ("repair it.", "OMN-9001"),
        ("kind: analysis\nread it", "OMN-9001"),
        ("repair it.", "ABC-1"),
    ],
    ids=["code", "read-only", "other-project-ticket"],
)
def test_every_launched_job_is_told_the_rule_once(brief: str, ticket: str) -> None:
    text = _text(brief, ticket)

    assert _missing(text) == []
    assert text.count(lane_queue.DRAFT_HELD_LINE) == 1


def test_the_end_row_words_are_the_ones_that_queue_the_reading_line() -> None:
    said = lane_queue.DRAFT_HELD_LINE.partition("and the words: ")[2].partition(".")[0]
    row = (
        "2026-12-30T00:00:00Z | TERMINAL | lane=q-a | ticket=OMN-9001 | "
        f"outcome=done | pr=omnimarket#1 | head=0123abcd | {said}"
    )

    found = asked(
        [ModelSecondReaderRow(row_lane="q-a", raw_row=row)],
        "wants a second reader",
    )

    assert found == {"omnimarket#1": ("0123abcd", "q-a", "OMN-9001")}


def test_the_version_two_steps_end_on_a_draft_not_on_a_hand_off() -> None:
    steps = contract_default_settings().v2_steps

    assert "On READY the draft is finished." in steps
    assert "On CANNOT-CHECK it is finished too" in steps
    assert (
        "A finished draft stays a draft: a second reader who wrote none of the change "
        "accepts it first, and only the orchestrator marks it ready." in steps
    )
    assert "hand off" not in steps.lower()


def test_the_line_reads_to_the_launch_runner_as_no_order_to_open_a_pull_request() -> (
    None
):
    """The runner reads "open ... PR" as that order and refuses a lab line that carries no child ticket id."""
    assert re.search(r"\bopen", lane_queue.DRAFT_HELD_LINE) is None
