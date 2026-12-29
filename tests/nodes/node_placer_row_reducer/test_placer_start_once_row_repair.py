# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reopened line starts a new attempt: the sequence audited exit, reopen, consume, through ``handle``."""

from __future__ import annotations

from typing import Any

import pytest

from tests.nodes.node_placer_row_reducer.placer_row_builders import (
    FACTS,
    assignment,
    decide,
    event,
    granted,
    run,
    text,
)


def _applied(line: dict[str, Any], change: dict[str, Any]) -> dict[str, Any]:
    got = decide(line, change)
    assert got["reason"] == "applied", (change["kind"], got["reason"])
    return got["row"]


def _exit_reopen_mark(attempt: int) -> dict[str, Any]:
    """A consumed line at ``attempt`` is exited by audit, reopened, leased and marked again."""
    line = granted(attempt=attempt, assignment=assignment(attempt=attempt))
    line = _applied(
        line,
        event(
            "audited_exit",
            provenance="target_reading",
            run=run(attempt=attempt),
            slot="taken",
            no_process=True,
        ),
    )
    line = _applied(
        line,
        event("verdict", verdict="reopen", read_revision=1, read_send_number=1),
    )
    line = _applied(
        line,
        event("lease_asked", holder="placer-two", lease="ended", slot="free"),
    )
    return _applied(
        line,
        event(
            "marked",
            holder="placer-two",
            lease_number=line["lease_number"],
            grant_id="grant-6",
            assignment_digest="digest-6",
            facts=FACTS,
        ),
    )


@pytest.mark.parametrize("attempt", [1, 2], ids=["before_last", "at_last_allowed"])
def test_placer_start_once_reopen_after_audited_exit_takes_a_new_attempt(
    attempt: int,
) -> None:
    line = _exit_reopen_mark(attempt)
    assert line["assignment"]["attempt"] == attempt + 1
    again = run(
        grant_id="grant-6",
        assignment_digest="digest-6",
        send_number=2,
        lease_number=line["lease_number"],
        facts=FACTS,
    )
    old = decide(
        line,
        event(
            "consume_asked",
            holder="placer-two",
            lease="live",
            run=again | {"attempt": attempt},
        ),
    )
    assert old["reason"] == "stale"
    assert old["row"] == line
    assert old["intents"] == []
    fresh = decide(
        line,
        event(
            "consume_asked",
            holder="placer-two",
            lease="live",
            run=again | {"attempt": attempt + 1},
        ),
    )
    assert fresh["reason"] == "applied"


def test_placer_start_once_a_waiting_text_opened_by_the_exit_starts_at_attempt_one() -> (
    None
):
    line = granted(pending=text(2))
    line = _applied(
        line,
        event(
            "audited_exit",
            provenance="target_reading",
            run=run(),
            slot="taken",
            no_process=True,
        ),
    )
    line = _applied(
        line, event("verdict", verdict="reopen", read_revision=2, read_send_number=1)
    )
    assert line["attempt"] == 1


def test_placer_start_once_a_withdrawn_exited_line_reopens_with_a_new_attempt() -> None:
    line = _applied(
        granted(),
        event(
            "audited_exit",
            provenance="target_reading",
            run=run(),
            slot="taken",
            no_process=True,
        ),
    )
    line = _applied(
        line, event("verdict", verdict="withdraw", read_revision=1, read_send_number=1)
    )
    line = _applied(
        line, event("verdict", verdict="reopen", read_revision=1, read_send_number=1)
    )
    assert line["attempt"] == 2
    again = _applied(
        line, event("verdict", verdict="withdraw", read_revision=1, read_send_number=1)
    )
    line = _applied(
        again, event("verdict", verdict="reopen", read_revision=1, read_send_number=1)
    )
    assert line["attempt"] == 2
