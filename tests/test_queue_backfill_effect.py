# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue backfill effect appends at least ten valid lines to an emptied queue (OMN-27478)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_active_work_binding_compute.handlers.handler_active_work_binding import (
    parse_tracker_rows,
)
from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
    ModelReadingAnswer,
)
from omnimarket.nodes.node_queue_backfill_effect.cli import tracker_model_rows
from omnimarket.nodes.node_queue_backfill_effect.handlers.handler_queue_backfill_append import (
    HandlerQueueBackfillAppend,
)
from omnimarket.nodes.node_queue_backfill_effect.models.model_queue_backfill_append import (
    ModelQueueBackfillAppendRequest,
)

pytestmark = pytest.mark.unit


def facts() -> ModelQueueBackfillRequest:
    return ModelQueueBackfillRequest.model_validate(
        {
            "sprint_tickets": [
                {
                    "id": f"OMN-{i}",
                    "title": f"t{i}",
                    "criteria": ["AC1: x"],
                    "fix_site": "omnimarket@dev:src/omnimarket/__init__.py",
                }
                for i in range(1, 13)
            ],
            "live_claim_tickets": ["OMN-12"],
        }
    )


def test_emptied_queue_file_gets_at_least_ten_valid_lines(tmp_path: Path) -> None:
    q = tmp_path / "goal-backlog.tsv"
    q.write_text("")
    result = HandlerQueueBackfillAppend().handle(
        ModelQueueBackfillAppendRequest(queue_path=str(q), facts=facts())
    )
    rows = [r for r in q.read_text().splitlines() if r]
    assert result.appended == len(rows) == 11
    assert all(len(r.split("\t")) == 7 for r in rows)
    assert result.printed == rows


def test_non_empty_queue_still_gets_new_lines_and_never_repeats_a_ticket(
    tmp_path: Path,
) -> None:
    q = tmp_path / "goal-backlog.tsv"
    q.write_text("lane\tOMN-1\trepo\tlab\t-\tbrief\tsonnet\n")
    handler = HandlerQueueBackfillAppend()
    request = ModelQueueBackfillAppendRequest(queue_path=str(q), facts=facts())
    first = handler.handle(request)
    assert first.appended == 10
    rows = q.read_text().splitlines()
    assert rows[0].startswith("lane\tOMN-1\t")
    assert len(rows) == 11
    assert sum("\tOMN-1\t" in r for r in rows) == 1
    second = handler.handle(request)
    assert second.appended == 0
    assert q.read_text().splitlines() == rows


def test_unread_feed_prints_typed_line_not_queue_empty(tmp_path: Path) -> None:
    q = tmp_path / "goal-backlog.tsv"
    f = ModelQueueBackfillRequest.model_validate(
        {"unread_sources": [{"source": "ticket-feed", "reason": "snapshot failed"}]}
    )
    result = HandlerQueueBackfillAppend().handle(
        ModelQueueBackfillAppendRequest(queue_path=str(q), facts=f)
    )
    assert result.printed == ["TICKET-FEED-UNREAD reason=snapshot failed"]
    assert not q.exists()


FIXTURE = Path(__file__).parent / "fixtures" / "active_work_live_table.md"


def _tracker_facts() -> str:
    def t(n: int, **extra: object) -> dict[str, object]:
        return {"id": f"OMN-{n}", "title": f"t{n}", "criteria": ["AC1: x"], **extra}

    return json.dumps(
        {
            "tickets": [
                t(9001),
                t(9002),
                t(9003),
                t(9004),
                t(9005, umbrella=True),
            ]
        }
    )


def _run_tracker(queue: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_queue_backfill_effect",
            str(queue),
            "--tracker",
            str(FIXTURE),
        ],
        input=_tracker_facts(),
        capture_output=True,
        text=True,
        check=False,
    )


def test_tracker_file_live_header_rows_are_read() -> None:
    rows = parse_tracker_rows(FIXTURE.read_text())
    assert [(r.row_id, r.tickets, r.state, r.next_step) for r in rows][:2] == [
        (
            "A301",
            "OMN-9001",
            "STALLED lane ended merged",
            "read the result on the running system",
        ),
        ("A302", "OMN-9002", "STALLED lane ended partial", "finish the change"),
    ]
    assert [r.row_id for r in rows] == [f"A30{i}" for i in range(1, 7)]
    assert rows[0].pr == "omnimarket#9001 merged, omnimarket#9002 closed"


def test_tracker_file_admitted_rows_become_lines_and_second_run_appends_none(
    tmp_path: Path,
) -> None:
    q = tmp_path / "goal-backlog.tsv"
    q.write_text("")
    first = _run_tracker(q)
    assert first.returncode == 0, first.stderr
    rows = [r for r in q.read_text().splitlines() if r]
    assert [r.split("\t")[1] for r in rows] == ["OMN-9001"]
    assert len(rows[0].split("\t")) == 7
    second = _run_tracker(q)
    assert second.returncode == 0, second.stderr
    assert [r for r in q.read_text().splitlines() if r] == rows


def test_tracker_file_each_skipped_row_is_printed_with_its_reason(
    tmp_path: Path,
) -> None:
    q = tmp_path / "goal-backlog.tsv"
    out = _run_tracker(q).stdout.splitlines()
    assert "SKIPPED A302 OMN-9002 has-open-pr" in out
    assert "SKIPPED A303 OMN-9003 mac-only" in out
    assert "SKIPPED A304 OMN-9004 label-waiting-release" in out
    assert "SKIPPED A306 OMN-9006 ticket-facts-absent" in out
    assert any(line.startswith("NEEDS-CHILD-TICKET A305") for line in out)
    again = _run_tracker(q).stdout.splitlines()
    assert "SKIPPED A301 OMN-9001 already-queued" in again


def test_tracker_file_flags_of_each_row_are_read() -> None:
    rows = {r.row_id: r for r in tracker_model_rows(FIXTURE.read_text(), {})}
    assert rows["A301"].prs_terminal
    assert not rows["A301"].has_open_pr
    assert rows["A302"].has_open_pr
    assert not rows["A302"].prs_terminal
    assert rows["A303"].mac_only
    assert rows["A301"].label == "STALLED"
    assert rows["A304"].label == "WAITING-RELEASE"


def test_tracker_rows_join_the_newest_reading_answer_by_ticket() -> None:
    base = {r.row_id: r for r in tracker_model_rows(FIXTURE.read_text(), {})}
    ticket_id = base["A301"].ticket.id
    answers = {
        ticket_id: ModelReadingAnswer(
            ticket=ticket_id, outcome="blocked", merged_since=True
        )
    }
    rows = {r.row_id: r for r in tracker_model_rows(FIXTURE.read_text(), {}, answers)}
    assert rows["A301"].reading_answer == "blocked"
    assert rows["A301"].merged_since_answer
    assert base["A301"].reading_answer is None
    assert not base["A301"].merged_since_answer
