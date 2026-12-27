# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: a pass stopped at any store operation, a lost notice, and a reading that is not complete."""

from __future__ import annotations

import contextlib
import inspect
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    PLACED,
    T0,
    _Lab,
    _line,
    _row,
    _unnumbered,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_repairs import (
    _at,
    _held,
    _Record,
)

pytestmark = pytest.mark.unit


class _DiedError(RuntimeError):
    pass


class _StopAt:
    """The store of the queue; before the ``stop``-th operation after the reading of the record, ``then`` runs once."""

    def __init__(self, lab: _Lab, stop: int, then: Callable[[], None]) -> None:
        self.real: InMemoryFloorStateStore = lab.queue._store
        self.stop = stop
        self.then = then
        self.seen = 0
        self.armed = False
        self.fired = False
        lab.queue._store = self
        reader = lab._reader

        def reading() -> Any:
            read = reader()

            def armed(sent: Mapping[str, datetime]) -> Any:
                found = read(sent)
                if not self.fired:
                    self.armed = True
                return found

            return armed

        lab._reader = reading  # type_of the bound method stays a factory

    def _step(self) -> None:
        if not self.armed or self.fired:
            return
        self.seen += 1
        if self.seen == self.stop:
            self.fired = True
            self.then()

    def load(self, key: str) -> Any:
        self._step()
        return self.real.load(key)

    def compare_and_set(self, *args: Any) -> bool:
        self._step()
        return bool(self.real.compare_and_set(*args))


def _sent_once(road: str, cause: str) -> tuple[_Lab, dict[str, Any]]:
    lab = _Lab()
    lab.answer = PLACED if road == "finished" else None
    lab.run("run-1")
    lab.answer = PLACED
    lab.at(1200)
    ended = T0 + timedelta(seconds=60)
    if cause == "crash":
        lab.ledger = [_row("TERMINAL", "q-a", ended, " | outcome=blocked")]
        return lab, {
            "crashed": {"q-a": ended},
            "why": {"q-a": "ended-blocked"},
            "notes": {"q-a": {"outcome": "blocked"}},
        }
    if cause == "host":
        return lab, {"host_state": {"q-a": (ended, "no-host")}}
    said = "status=intake-refused exit=2\nREFUSED SITE-UNDECLARED the line"
    return lab, {"runner_refused": {"q-a": (ended, 2, said)}}


def _snapshot(lab: _Lab) -> tuple[dict[str, Any], str]:
    return lab.row(), lab.queue.document("q-a") or ""


@pytest.mark.parametrize("cause", ["crash", "host", "refusal"])
@pytest.mark.parametrize("road", ["finished", "unsettled"])
def test_late_pass_changes_nothing_of_a_later_send(road: str, cause: str) -> None:
    for stop in range(1, 80):
        lab, inputs = _sent_once(road, cause)
        after_b: list[tuple[bool, dict[str, Any], str]] = []

        def second(
            lab: _Lab = lab,
            inputs: dict[str, Any] = inputs,
            after_b: list[tuple[bool, dict[str, Any], str]] = after_b,
        ) -> None:
            before = len(lab.sent)
            lab.read("run-b", **inputs)
            after_b.append((len(lab.sent) > before, *_snapshot(lab)))

        hook = _StopAt(lab, stop, second)
        lab.read("run-a", **inputs)
        if not hook.fired:
            assert stop > 2
            return
        sends = lab.sent.count("q-a")
        row = lab.row()
        assert sends <= 2, f"stop={stop}"
        assert int(row.get("restarts", 0)) <= 1, f"stop={stop}"
        assert int(row.get("host_state_ends", 0)) <= 1, f"stop={stop}"
        assert row["send_no"] == sends, f"stop={stop}"
        b_sent, b_row, b_document = after_b[0]
        if b_sent and b_row.get("send_no") == 2:
            # What the second pass sent, the late one leaves as it is.
            for key in ("send_no", "state", "start", "restarts", "host_state_ends"):
                assert row.get(key) == b_row.get(key), f"stop={stop} {key}"
            assert lab.queue.document("q-a") == b_document, f"stop={stop}"
    raise AssertionError("the pass never ran to its end")


# S2: no receipt ties itself to a send, so none ends a hold.
@pytest.mark.parametrize(("sent", "begun"), [(0.0, 5), (0.5, 0)])
def test_no_receipt_ends_a_hold(tmp_path: Path, sent: float, begun: int) -> None:
    lab = _Lab()
    lab.at(sent).run("run-1")
    record = _Record(lab, tmp_path)
    record.lab.at(1200)
    record.pass_("run-2")
    # Begun in the send's own second, before it, with no word on whether it was placed.
    record.receipt("r1", _at(begun), _at(60), placed=None)
    record.lab.at(1800)
    record.pass_("run-3")
    assert record.lab.row()["start"] == "unresolved"
    assert record.lab.row()["held_reason"]
    assert record.lab.sent == ["q-a"]


# S3: a closing and its report are one write.
def _refused_for_good() -> tuple[_Lab, dict[str, Any]]:
    return _sent_once("finished", "refusal")


def _legacy_refused() -> tuple[_Lab, dict[str, Any]]:
    lab, inputs = _sent_once("finished", "refusal")
    _unnumbered(lab)
    return lab, inputs


def _ended_twice() -> tuple[_Lab, dict[str, Any]]:
    lab, inputs = _sent_once("finished", "crash")
    row = {**lab.row(), "restarts": 1}
    version = lab.queue._store.load("workqueue:lease:q-a").version
    assert lab.queue._write("q-a", version, row)
    return lab, inputs


@pytest.mark.parametrize("case", [_refused_for_good, _legacy_refused, _ended_twice])
def test_report_of_a_closed_send_survives_a_death_at_each_step(
    case: Callable[[], tuple[_Lab, dict[str, Any]]],
) -> None:
    for stop in range(1, 60):
        lab, inputs = case()

        def die() -> None:
            raise _DiedError

        hook = _StopAt(lab, stop, die)
        with contextlib.suppress(_DiedError):
            lab.read("run-a", **inputs)
        died, hook.fired = hook.fired, True
        lab.at(2400).read("run-b", **inputs)
        lab.at(3000).read("run-c", **inputs)
        rows = [each for each in lab.owed if "| state=queue-" in each]
        assert rows, f"stop={stop} nothing was reported"
        assert len(set(rows)) == 1, f"stop={stop} {set(rows)}"
        assert " | ticket=OMN-1 | " in rows[0], f"stop={stop}"
        assert lab.sent == ["q-a"], f"stop={stop}"
        if not died:
            return
    raise AssertionError("the pass never ran to its end")


@pytest.mark.parametrize("case", [_refused_for_good, _legacy_refused, _ended_twice])
def test_report_keeps_its_bytes_when_the_document_is_replaced(
    case: Callable[[], tuple[_Lab, dict[str, Any]]],
) -> None:
    lab, inputs = case()
    lab.read("run-a", **inputs)
    first = lab.owed[-1]
    text = lab.queue.document("q-a") or ""
    lab.queue.put_document("q-a", text.replace("\tOMN-1\t", "\tOMN-9\t"))
    lab.at(3000).read("run-b", **inputs)
    assert lab.owed[-1] == first
    transition = first.partition("| transition=")[2].split(" | ")[0]
    assert lab.queue.clear_pending("q-a", transition)
    count = len(lab.owed)
    lab.at(3600).read("run-c", **inputs)
    assert len(lab.owed) == count


# S4: without a complete reading nothing is concluded from a name.
def test_the_plan_takes_no_pass_without_a_reader() -> None:
    parameter = inspect.signature(lane_queue.plan_tick).parameters["send_reader"]
    assert parameter.default is inspect.Parameter.empty


@pytest.mark.parametrize("answer", [PLACED, None])
def test_an_unread_lane_is_held_whatever_the_lookback_names(
    answer: tuple[int, str] | None,
) -> None:
    lab = _Lab()
    lab.answer = answer
    lab.run("run-1")
    lab.at(1200)
    lane_queue.plan_tick(
        lab.queue,
        placer="run-2",
        room=1,
        claimed={"q-a"},
        crashed={"q-a": T0 + timedelta(seconds=60)},
        now=lab.now,
        bounds=lane_queue.ModelLaneQueueBounds(
            max_parallel=1,
            max_attempts=3,
            max_stop_answers_in_a_row=3,
            pool_host="lab",
            shortfall_percent=25,
            settle_seconds=900,
            claim_grace_seconds=900,
            claim_lookback_seconds=10800,
            max_restarts=1,
        ),
        send_reader=lambda _sent: {},
    )
    assert lab.row()["start"] == "unresolved"
    assert lab.row()["held_reason"]
    assert lab.sent == ["q-a"]


# A line from before sends were numbered whose lane crashed is not sent again, and it is told.
def test_a_crashed_old_line_stays_held_and_told(tmp_path: Path) -> None:
    record = _held(tmp_path)
    _unnumbered(record.lab)
    record.lab.ledger = [
        _row("CLAIM", "q-a", _at(10), " | run=r1"),
        _row("TERMINAL", "q-a", _at(60), " | run=r1 | outcome=partial"),
    ]
    record.lab.at(1200)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    assert record.lab.row()["held_reason"]
    record.lab.at(90000)
    record.pass_("run-3")
    assert record.lab.row()["held_reason"]
    assert record.lab.sent == ["q-a"]
    record.lab.ledger.append(_row("CLAIM", "q-a", _at(90100), " | run=r2"))
    record.lab.at(90200)
    record.pass_("run-4")
    assert record.lab.row()["start"] == "started"


def test_report_names_the_ticket_the_send_was_made_for() -> None:
    lab, inputs = _sent_once("finished", "refusal")
    lab.queue.put_document("q-a", lane_queue.read_lines(_line("q-a", 9))["q-a"])
    lab.read("run-a", **inputs)
    assert " | ticket=OMN-1 | " in lab.owed[-1]


def test_a_repair_that_a_later_send_overtook_is_not_written() -> None:
    lab, _inputs = _sent_once("finished", "host")
    queue = lab.queue
    real = queue._store

    class Overtaken:
        """Between the repair's reading of the row and its write, the line is sent again."""

        def __init__(self) -> None:
            self.fired = False

        def load(self, key: str) -> Any:
            return real.load(key)

        def compare_and_set(self, key: str, *args: Any) -> bool:
            if key.endswith("document:q-a") and not self.fired:
                self.fired = True
                assert queue.dispose("q-a", 1, state="released", reason="x")
                assert queue.lease("q-a", "run-b")
                assert queue.mark_started("q-a", "run-b")
            return bool(real.compare_and_set(key, *args))

    queue._store = Overtaken()
    before = queue.document("q-a")
    assert queue.repair_document("q-a", 1, f"{before} stale") is False
    assert queue.document("q-a") == before
    assert lab.row()["send_no"] == 2
    # Nor is it written, or the line leased, by one that still names the first send.
    lab.at(9000)
    assert queue.repair_document("q-a", 1, f"{before} stale") is False
    assert queue.lease("q-a", "run-z", send_no=1) is False
    assert queue.lease("q-a", "run-z", send_no=2) is True


def test_a_crashed_old_line_before_its_waiting_time_is_not_closed(
    tmp_path: Path,
) -> None:
    record = _held(tmp_path)
    _unnumbered(record.lab)
    record.lab.ledger = [_row("TERMINAL", "q-a", _at(60), " | outcome=partial")]
    record.lab.at(600)
    record.pass_("run-2", crashed={"q-a": _at(60)})
    assert record.lab.sent == ["q-a"]
    assert record.lab.row().get("start") != "started"
    record.lab.at(1200)
    record.pass_("run-3", crashed={"q-a": _at(60)})
    assert record.lab.row()["held_reason"]
    assert record.lab.sent == ["q-a"]


def test_an_old_line_already_settled_is_not_opened_by_a_crash(tmp_path: Path) -> None:
    record = _held(tmp_path)
    _unnumbered(record.lab)
    record.lab.ledger = [_row("CLAIM", "q-a", _at(10), " | run=r1")]
    record.lab.at(300)
    record.pass_("run-2")
    assert record.lab.row()["start"] == "started"
    record.lab.ledger.append(
        _row("TERMINAL", "q-a", _at(400), " | run=r1 | outcome=blocked")
    )
    record.lab.at(1200)
    record.pass_("run-3", crashed={"q-a": _at(400)})
    assert record.lab.sent == ["q-a"]
