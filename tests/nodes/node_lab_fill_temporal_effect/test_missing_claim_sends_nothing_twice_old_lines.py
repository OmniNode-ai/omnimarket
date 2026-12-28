# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: a line sent before sends were numbered keeps the rule it was sent under, throughout.

It is never read by name, never held, never told, and holds neither its ticket nor its pull request beyond what it held
before. The promise that a missing claim sends nothing twice counts for numbered sends.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import pytest

from tests.nodes.node_lab_fill_temporal_effect import plan_step as lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    PLACED,
    T0,
    _Lab,
    _line,
    _row,
)

pytestmark = pytest.mark.unit


def _old(lab: _Lab, lane: str = "q-a", *, sent_at: datetime | None = None) -> None:
    """Rewrite the row as one stored before sends were numbered."""
    read = lab.queue._store.load(f"workqueue:lease:{lane}")
    row = {
        k: v
        for k, v in (lab.queue.row(lane) or {}).items()
        if k not in ("send_no", "start", "send_ticket", "send_prs")
    }
    if sent_at is not None:
        row["started_at"] = sent_at.isoformat()
        if "placed_at" in row:
            row["placed_at"] = sent_at.isoformat()
    assert lab.queue._write(lane, read.version, row)


def _stored_old(lab: _Lab, lane: str, ticket: int, sent_at: datetime) -> None:
    lab.queue.enqueue_documents(lane_queue.read_lines(_line(lane, ticket)))
    read = lab.queue._store.load(f"workqueue:lease:{lane}")
    stamp = sent_at.isoformat()
    row = {"state": "done", "started_at": stamp, "placed_at": stamp}
    assert lab.queue._write(lane, read.version, row)


def _enqueue(lab: _Lab, lane: str, ticket: int, *, p0: bool = False) -> None:
    text = _line(lane, ticket)
    if p0:
        text = text.replace("fix it", "fix it\\npriority: P0")
    lab.queue.enqueue_documents(lane_queue.read_lines(text))


def test_missing_claim_sends_nothing_twice_old_lines_are_never_read_by_name() -> None:
    lab = _Lab()
    lab.run("run-1")
    _old(lab, sent_at=T0 - timedelta(days=1))
    for n in range(700):
        _stored_old(
            lab, f"q-old-{n:03d}", 1000 + n, T0 - timedelta(days=12, seconds=-n)
        )
    _enqueue(lab, "q-new", 2)
    asked: list[str] = []

    def read(sent: Mapping[str, datetime]) -> Mapping[str, Any]:
        asked.extend(sent)
        return {}

    lab.at(1200).run(
        "run-2",
        room=1,
        send_reader=read,
        on_transition=lab.owed.append,
        crashed={"q-old-000": T0 - timedelta(days=11)},
    )
    assert asked == []
    assert lab.sent == ["q-a", "q-new"]
    assert lab.owed == []


@pytest.mark.parametrize("answer", [PLACED, None], ids=["finished", "unsettled"])
def test_missing_claim_sends_nothing_twice_old_lines_are_never_held_or_told(
    answer: tuple[int, str] | None,
) -> None:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    _old(lab)
    lab.at(1200).read("run-2")
    assert "held_reason" not in lab.row()
    assert not lab.row().get("owed")
    assert lab.owed == []


def test_missing_claim_sends_nothing_twice_old_lines_partial_and_died_send_twice() -> (
    None
):
    """A claim, then a partial end, then the lane died: two sends, as before sends were numbered."""
    lab = _Lab()
    lab.run("run-1")
    _old(lab)
    ended = T0 + timedelta(seconds=120)
    lab.ledger = [
        _row("CLAIM", "q-a", T0 + timedelta(seconds=60), " | run=r1"),
        _row("TERMINAL", "q-a", ended, " | run=r1 | outcome=partial"),
    ]
    lab.at(1200).read(
        "run-2",
        claimed={"q-a"},
        crashed={"q-a": ended},
        why={"q-a": "ended-partial"},
    )
    assert lab.sent == ["q-a", "q-a"]
    assert int(lab.row()["restarts"]) == 1
    assert lab.row()["send_no"] == 1
    # The second send is numbered: with no claim of it, it is held and not sent a third time.
    lab.ledger = []
    lab.at(9000).read("run-3", claimed=set())
    assert lab.sent == ["q-a", "q-a"]
    assert lab.row()["held_reason"]


def test_missing_claim_sends_nothing_twice_old_lines_past_the_lookback_stay_done() -> (
    None
):
    lab = _Lab()
    lab.run("run-1")
    _old(lab)
    _enqueue(lab, "q-b", 1)
    lab.at(90000).read("run-2", room=2)
    assert lab.sent == ["q-a", "q-b"]
    assert lab.row()["state"] == "done"
    assert lab.owed == []
    with pytest.raises(Exception, match="already done"):
        lane_queue.retire_line(
            lab.queue, "q-a", "run-z", "not wanted", holds_claim=lambda _: False
        )


def test_missing_claim_sends_nothing_twice_old_lines_expired_lease_frees_the_ticket() -> (
    None
):
    """An expired lease of an old send holds no ticket: a waiting sibling marked P0 is sent."""
    lab = _Lab()
    lab.answer = None
    lab.run("run-1")
    _old(lab)
    _enqueue(lab, "q-b", 1, p0=True)
    lab.answer = PLACED
    lab.at(1200).read("run-2", room=1)
    assert lab.sent == ["q-a", "q-b"]
    assert lab.owed == []


def test_missing_claim_sends_nothing_twice_old_lines_and_their_pull_request() -> None:
    """Past the lookback an old send holds no pull request: a second lane of it is sent."""
    lab = _Lab()
    named = "\tlab\tomnimarket#5\t"
    lab.queue.put_document("q-a", _line("q-a", 1).replace("\tlab\t-\t", named).strip())
    lab.run("run-1")
    _old(lab)
    second = _line("q-b", 2).replace("\tlab\t-\t", named)
    lab.queue.enqueue_documents(
        lane_queue.read_lines(
            second.replace("fix it", "fix it\\nsecond-lane-pr=omnimarket#5")
        )
    )
    lab.at(90000).read("run-2", room=2)
    assert lab.sent == ["q-a", "q-b"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"host_state": {"q-a": (T0 - timedelta(seconds=60), "no-host")}},
        {
            "runner_refused": {
                "q-a": (
                    T0 - timedelta(seconds=60),
                    2,
                    "status=intake-refused exit=2\nREFUSED SITE-UNDECLARED the line",
                )
            }
        },
    ],
    ids=["host", "runner"],
)
def test_missing_claim_sends_nothing_twice_on_a_failed_start_older_than_the_send(
    kwargs: Mapping[str, Any],
) -> None:
    lab = _Lab()
    lab.run("run-1")
    lab.at(1200).read("run-2", **kwargs)
    assert lab.sent == ["q-a"]
    assert lab.row()["state"] == "done"
    assert int(lab.row().get("restarts", 0)) == 0


def test_missing_claim_sends_nothing_twice_old_lines_with_a_claim_are_not_reopened() -> (
    None
):
    lab = _Lab()
    lab.run("run-1")
    _old(lab)
    plan = lab.at(1200).read("run-2", claimed={"q-a"})
    assert plan.never_started == ()
    assert int(lab.row().get("restarts", 0)) == 0
    assert lab.sent == ["q-a"]
    assert lab.row()["state"] == "done"
