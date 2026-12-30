# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: reading a kept day again never keeps a pass from being complete.

Held lines of many different days, through the queue verbs of the schedule, over a record that answers slowly on a
clock of its own.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import (
    handler_record_reading,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
    KEPT_DAY_KEY,
    READING_STEP_KEY,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_sent_lines import (
    HandlerSentLines,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_reading_step import (
    _Pass,
    _row,
)

pytestmark = pytest.mark.unit

_NOON = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_NO_HOST = " | status=no-host | host=none | exit=75"
#: The claim arrives no earlier than this pass, so a day read once long ago has to be read again for it.
_LATE_FROM = 12


_sends_to_read = HandlerSentLines.sends_to_read


@dataclass
class _Counts:
    complete: int = 0
    first_complete: int = 0
    repairs: int = 0
    late_arrived: int = 0
    late_seen: int = 0
    #: The most passes any kept day went without its oldest check moving.
    longest_unread: int = 0


def _model(world: _Pass, held: int, passes: int) -> _Counts:
    """``held`` lines, each sent on a day of its own. The oldest has a proven failed start; the claim of a line in the
    middle arrives only after its day was read whole."""
    world.clock[0] = _NOON
    sent = {
        n: world.sent(f"q-{n:03d}", 1000 + n, timedelta(days=n))
        for n in range(1, held + 1)
    }
    failed, late = f"q-{held:03d}", f"q-{held // 2:03d}"
    world.reader.rows = [
        _row("STATUS", failed, sent[held] + timedelta(seconds=30), _NO_HOST)
    ]
    claim = _row("CLAIM", late, sent[held // 2] + timedelta(seconds=30), " | run=r1")
    day = sent[held // 2].date().isoformat()
    lanes = [f"q-{n:03d}" for n in sent]
    counts = _Counts()
    #: Per kept day: its oldest check and the pass at which that last moved.
    moved: dict[str, tuple[str, int]] = {}
    for number in range(1, passes + 1):
        world.run(0 if number == 1 else 600)
        step = world.queue.document(READING_STEP_KEY)
        kept = world.queue.readings(lanes)
        # The lines this pass had to read: a line settled as started is left alone.
        asked = _sends_to_read(world.queue, world.queue.rows(), [])
        if all(kept.get(lane, {}).get("done") == step for lane in asked):
            counts.complete += 1
            counts.first_complete = counts.first_complete or number
        oldest: dict[str, str] = {}
        for lane in asked:
            for each in kept.get(lane, {}).get("days", ()):
                check = kept[lane]["checked"].get(each, "")
                oldest[each] = min(oldest.get(each, check), check)
        for each, check in oldest.items():
            if moved.get(each, ("", 0))[0] != check:
                moved[each] = (check, number)
            counts.longest_unread = max(counts.longest_unread, number - moved[each][1])
        if not counts.late_arrived:
            if number >= _LATE_FROM and day in kept.get(late, {}).get("days", ()):
                counts.late_arrived = number
                world.reader.rows.append(claim)
        elif not counts.late_seen and claim["raw_row"] in kept[late]["rows"]:
            counts.late_seen = number
    counts.repairs = [lane for lane, _ in world.started].count(failed)
    return counts


@pytest.mark.parametrize(
    ("held", "cost", "passes"), [(40, 30, 70), (60, 11, 90), (15, 30, 30)]
)
def test_missing_claim_sends_nothing_twice_and_held_days_do_not_stop_the_repair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    held: int,
    cost: int,
    passes: int,
) -> None:
    counts = _model(_Pass(tmp_path, monkeypatch, capsys, cost=cost), held, passes)
    assert counts.first_complete in range(1, 9), f"no early complete pass: {counts}"
    assert counts.complete >= passes - 8, f"passes left incomplete: {counts}"
    assert counts.repairs == 1, f"the proven failed start was not repaired: {counts}"
    assert counts.late_seen, f"the late claim was never read: {counts}"
    # One kept day a pass, over all held days: each is read again within that many passes.
    assert counts.late_seen - counts.late_arrived <= held + 8, f"{counts}"
    assert 0 < counts.longest_unread <= held + 8, f"a kept day waited: {counts}"


def _three_days(world: _Pass) -> list[str]:
    """q-a sent three days ago, q-b and q-c two days ago, so two lines keep the same days. One pass keeps them all."""
    world.clock[0] = _NOON
    for lane, ticket, days in (("q-a", 1, 3), ("q-b", 2, 2), ("q-c", 3, 2)):
        world.sent(lane, ticket, timedelta(days=days, hours=1))
    world.run(0)
    lanes = ["q-a", "q-b", "q-c"]
    assert set(world.queue.readings(lanes)["q-b"]["days"]), "no day was kept"
    return lanes


def _again(world: _Pass, seconds: int = 600) -> list[tuple[str, list[str]]]:
    """One more pass: each read by name it begun, as the day it starts on and the lanes it names."""
    world.reader.asked.clear()
    world.run(seconds)
    return [
        (str(query["since"])[:10], sorted(query["lanes"]))
        for _, _, query in world.reader.asked
    ]


def _today(world: _Pass) -> str:
    return world.clock[0].date().isoformat()


def _checks(world: _Pass, lanes: list[str], day: str) -> dict[str, str]:
    """When each lane keeping ``day`` had it checked."""
    return {
        lane: kept["checked"][day]
        for lane, kept in world.queue.readings(lanes).items()
        if day in kept["days"]
    }


def _complete(world: _Pass, lanes: list[str]) -> bool:
    step = world.queue.document(READING_STEP_KEY)
    return all(kept["done"] == step for kept in world.queue.readings(lanes).values())


def test_missing_claim_sends_nothing_twice_and_one_kept_day_a_pass_is_read_for_all_its_lanes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    lanes = _three_days(world)
    days = sorted(
        {day for kept in world.queue.readings(lanes).values() for day in kept["days"]}
    )
    turns = []
    for _ in range(2 * len(days)):
        asked = _again(world)
        kept = [each for each in asked if each[0] != _today(world)]
        assert len(kept) == 1, f"a pass read {len(kept)} kept days: {asked}"
        day, named = kept[0]
        assert asked[-1] == kept[0], f"the kept day was not read last: {asked}"
        checks = _checks(world, lanes, day)
        assert named == sorted(checks), (
            f"not every lane keeping {day} was read: {named}"
        )
        stamp = world.clock[0].strftime("%Y-%m-%dT%H:%M:%SZ")
        assert set(checks.values()) == {stamp}, (
            f"the mark of {day} did not move: {checks}"
        )
        turns.append(day)
    assert sorted(turns[: len(days)]) == days == sorted(turns[len(days) :]), (
        f"not each kept day once a round: {turns}"
    )


def test_missing_claim_sends_nothing_twice_and_a_kept_day_that_fails_moves_no_mark(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    lanes = _three_days(world)
    bad = min(day for day in world.queue.readings(lanes)["q-a"]["days"])
    before = _checks(world, lanes, bad)
    # Every read of that day is ended at its limit; the step has time left after it.
    world.reader.cost_of = lambda query: (
        100000.0 if str(query["since"]).startswith(bad) else 0.0
    )
    turns = []
    for _ in range(5):
        asked = _again(world)
        turns += [day for day, _ in asked if day != _today(world)]
        assert _complete(world, lanes), (
            "a kept day decided whether a reading is complete"
        )
        assert _checks(world, lanes, bad) == before, (
            "the mark moved after a failed read"
        )
    assert bad in turns
    assert len(set(turns) - {bad}) >= 2, (
        f"the failing day held the others back: {turns}"
    )


def test_missing_claim_sends_nothing_twice_and_a_kept_day_with_no_time_left_goes_first_next(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    lanes = _three_days(world)
    loaded = fill.load_queue_config(str(tmp_path))
    # A request that may outlast what is left of the step.
    loaded["lane_rows"]["timeout_seconds"] = 1000
    monkeypatch.setattr(fill, "load_queue_config", lambda _root: loaded)
    today = _today(world)
    # The read of the open day takes the whole step, so no kept day is begun.
    world.reader.cost_of = lambda query: (
        450.0 if str(query["since"]).startswith(today) else 0.0
    )
    assert [day for day, _ in _again(world)] == [today]
    assert _complete(world, lanes), "a kept day decided whether a reading is complete"
    world.reader.cost_of = lambda _query: 0.0
    asked = _again(world)
    assert len(asked) == 2, f"one kept day a pass: {asked}"
    assert asked[0][0] != today, f"the owed kept day did not go first: {asked}"
    # Paid: the pass after reads it last again.
    assert _again(world)[0][0] == today

    # A kept day the deadline cuts is owed too, keeps its mark and stays the next one.
    def cut(query: dict[str, Any]) -> float:
        return 400.0 if str(query["since"]).startswith(today) else 100.0

    world.reader.cost_of = cut
    asked = _again(world)
    cut_day = asked[-1][0]
    assert cut_day != today
    stamp = world.clock[0].strftime("%Y-%m-%dT%H:%M:%SZ")
    assert stamp not in _checks(world, lanes, cut_day).values()
    world.reader.cost_of = lambda _query: 0.0
    assert _again(world)[0][0] == cut_day


def test_missing_claim_sends_nothing_twice_and_an_owed_kept_day_waits_for_an_unread_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    _three_days(world)
    world.queue.put_document(KEPT_DAY_KEY, '{"owed": true, "tried": {}}')
    world.sent("q-new", 4, timedelta(days=4))
    asked = _again(world)
    assert "q-new" in asked[0][1], f"the kept day went before an unread one: {asked}"


def test_missing_claim_sends_nothing_twice_and_a_kept_day_of_many_lanes_is_read_in_parts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    lanes = _three_days(world)
    monkeypatch.setattr(handler_record_reading, "_LANES_A_READ", 2)
    real = subprocess.run

    def refuse_two(argv: list[str], *args: Any, **more: Any) -> Any:
        query = json.loads(more["input"]) if argv[0] == "read" else {}
        if len(query.get("lanes", ())) > 1 and not query["since"].startswith(
            _today(world)
        ):
            said = "answer of 9 bytes against the bound of 1 bytes"
            return subprocess.CompletedProcess(argv, 1, "", said)
        return real(argv, *args, **more)

    monkeypatch.setattr(subprocess, "run", refuse_two)
    for _ in range(3):
        world.reader.asked.clear()
        world.run()
        kept = [
            (str(query["since"])[:10], query["lanes"])
            for _, _, query in world.reader.asked
            if not str(query["since"]).startswith(_today(world))
        ]
        day = kept[0][0]
        assert sorted(lane for _, part in kept for lane in part) == sorted(
            _checks(world, lanes, day)
        )
        stamp = world.clock[0].strftime("%Y-%m-%dT%H:%M:%SZ")
        assert set(_checks(world, lanes, day).values()) == {stamp}


class _RefusingKeptDayNote(InMemoryFloorStateStore):
    refusing = False

    def compare_and_set(self, key: str, *args: Any) -> bool:
        if self.refusing and key.endswith(KEPT_DAY_KEY):
            return False
        return bool(super().compare_and_set(key, *args))


def test_missing_claim_sends_nothing_twice_and_an_unstored_kept_day_note_stops_no_reading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RefusingKeptDayNote()
    world = _Pass(tmp_path, monkeypatch, capsys, store=store)
    lanes = _three_days(world)
    # A kept day is owed, so it is read before the parts; the note that it was read cannot be stored.
    world.queue.put_document(KEPT_DAY_KEY, '{"owed": true, "tried": {}}')
    store.refusing = True
    asked = _again(world)
    assert [day for day, _ in asked][-1] == _today(world), f"no part read: {asked}"
    assert _complete(world, lanes), "an unstored note stopped the reading"


def test_missing_claim_sends_nothing_twice_and_many_proven_failed_starts_are_all_repaired(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every day since a send is read again after its proof. That work grows with the held lines and a deadline ends it:
    what it read counts in the next pass, so every line still gets its verdict."""
    world = _Pass(tmp_path, monkeypatch, capsys, cost=30)
    world.clock[0] = _NOON
    lanes = [f"q-{n:03d}" for n in range(1, 41)]
    world.reader.rows = [
        _row(
            "STATUS",
            lane,
            world.sent(lane, 1000 + n, timedelta(days=n)) + timedelta(seconds=30),
            _NO_HOST,
        )
        for n, lane in enumerate(lanes, 1)
    ]
    for _ in range(30):
        world.run()
    started = [lane for lane, _ in world.started]
    assert sorted(started) == lanes, f"not each line repaired once: {started}"
