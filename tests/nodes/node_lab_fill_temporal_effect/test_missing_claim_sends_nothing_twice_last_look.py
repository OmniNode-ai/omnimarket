# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: a kept proof, the full reading of a send and the last look before a second start.

Every case runs the queue verbs of the schedule. A second start happens only when every day since the send was read
again after its proof, and the record, read once more at the start itself, still allows it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
    stored_reader,
)
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _claim,
    _terminal,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice_reading_step import (
    _Pass,
    _row,
)

pytestmark = pytest.mark.unit

_NO_HOST = " | status=no-host | host=none | exit=75"
_FIXTURES = (Path, pytest.MonkeyPatch, pytest.CaptureFixture)


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Pass:
    return _Pass(tmp_path, monkeypatch, capsys)


def _starts(world: _Pass, lane: str = "q-a") -> int:
    """Second starts observed at the runner: the first send of these lines is made before the passes."""
    return [name for name, _ in world.started].count(lane)


def _refused_start(world: _Pass, ago: timedelta = timedelta(hours=1)) -> datetime:
    """q-a was sent, and the record proves its start failed."""
    sent_at = world.sent("q-a", 1, ago)
    world.reader.rows = [
        _row("STATUS", "q-a", sent_at + timedelta(seconds=30), _NO_HOST)
    ]
    return sent_at


def _until_verified(world: _Pass) -> None:
    """The pass that reads the proof and the pass that marks it, whose reading step reads every day again."""
    world.run(0)
    world.run()
    assert world.started == []
    assert world.row("q-a")["second"]["ground"] in ("failed", "end")


def _claim_at(at: datetime, run: str = "r1") -> dict[str, str]:
    return _row("CLAIM", "q-a", at, f" | run={run}")


def test_missing_claim_sends_nothing_twice_and_a_proven_failure_is_repaired_once(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    world.run()
    assert _starts(world) == 1
    assert world.row("q-a")["host_state_ends"] == 1
    assert "second" not in world.row("q-a")
    world.run()
    assert _starts(world) == 1


@pytest.mark.parametrize("late", ["claim-and-proof", "proof-only"])
def test_missing_claim_sends_nothing_twice_for_rows_late_behind_a_day_read_whole(
    world: _Pass, late: str
) -> None:
    """Before the full reading: a day kept as read whole is read again, one a pass, in turn."""
    sent_at = world.sent("q-a", 1, timedelta(days=3))
    world.run(0)
    assert sent_at.date().isoformat() in world.queue.readings(["q-a"])["q-a"]["days"]
    world.reader.rows = [
        _row("STATUS", "q-a", sent_at + timedelta(seconds=30), _NO_HOST)
    ]
    if late == "claim-and-proof":
        world.reader.rows.append(_claim_at(sent_at + timedelta(seconds=60)))
    for _ in range(10):
        world.run()
    assert _starts(world) == (0 if late == "claim-and-proof" else 1)


def test_missing_claim_sends_nothing_twice_and_every_day_is_read_again_after_the_proof(
    world: _Pass,
) -> None:
    sent_at = _refused_start(world, timedelta(days=3))
    world.run(0)
    days = world.queue.readings(["q-a"])["q-a"]["days"]
    assert len(days) >= 3
    world.reader.asked.clear()
    world.run()
    # The pass that marks the proof reads all of those days once more, in a record of their own.
    second = world.row("q-a")["second"]
    full = world.queue.readings(["q-a"])["q-a"]["full"]
    assert full["id"].startswith(f"1/failed/{second['at']}")
    assert full["days"] == days
    assert {query["since"][:10] for _, _, query in world.reader.asked} >= set(days)
    assert sent_at.date().isoformat() in full["days"]
    assert world.started == []


def test_missing_claim_sends_nothing_twice_when_the_full_reading_stops_and_goes_on(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys, cost=100)
    _refused_start(world, timedelta(days=12))
    for _ in range(16):
        world.run()
    assert _starts(world) == 1


def test_missing_claim_sends_nothing_twice_for_a_claim_after_the_full_reading(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    world.reader.rows.append(_claim_at(world.clock[0] + timedelta(seconds=1)))
    for _ in range(4):
        world.run()
    assert _starts(world) == 0
    # The bounded reading sees the claim too, so the waiting line is closed as already claimed.
    assert world.row("q-a")["state"] == "done"


def test_missing_claim_sends_nothing_twice_for_a_claim_at_the_covered_mark(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    upto = datetime.strptime(
        world.queue.readings(["q-a"])["q-a"]["upto"], "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=UTC)
    world.reader.rows.append(_claim_at(upto))
    world.run()
    assert _starts(world) == 0


def test_missing_claim_sends_nothing_twice_but_a_row_late_behind_the_mark_is_not_seen(
    world: _Pass,
) -> None:
    """The gap the design states: a row that arrives, after the full reading, behind what was already covered."""
    sent_at = _refused_start(world)
    _until_verified(world)
    world.reader.rows.append(_claim_at(sent_at + timedelta(seconds=60)))
    world.run()
    assert _starts(world) == 1


def test_missing_claim_sends_nothing_twice_and_a_crash_that_ages_out_is_still_acted_on(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    record = [
        _claim(sent_at + timedelta(seconds=30)),
        _terminal(sent_at + timedelta(seconds=60), "failed"),
    ]
    world.reader.rows = record
    # The reading by name is slow for longer than the lookback of the bounded reading.
    world.reader.cost = 100000
    world.run(0)
    assert world.row("q-a")["crash"]["why"] == "crashed"
    lookback = fill.load_queue_config(str(world.tmp_path))["bounds"][
        "claim_lookback_seconds"
    ]
    world.run(int(lookback) + 600)
    assert _starts(world) == 0
    world.reader.cost = 0
    for _ in range(4):
        world.run()
    assert _starts(world) == 1
    assert world.row("q-a")["restarts"] == 1
    assert "crash" not in world.row("q-a")


def test_missing_claim_sends_nothing_twice_when_a_late_claim_voids_an_unnamed_end(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=26))
    end = _terminal(sent_at + timedelta(hours=2), "partial", "")
    world.reader.rows = [_claim_at(sent_at + timedelta(seconds=30)), end]
    world.run(0)
    # Arrives late, behind a day that waits for its turn.
    world.reader.rows.append(_claim_at(sent_at + timedelta(seconds=90), "r2"))
    for _ in range(5):
        world.run()
    assert _starts(world) == 0


def test_missing_claim_sends_nothing_twice_for_a_claim_at_the_instant_of_the_end(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    at = sent_at + timedelta(seconds=60)
    world.reader.rows = [_terminal(at, "partial", "")]
    world.run(0)
    # The only claim, late, of exactly the time of the stored end: the end is not newer than it.
    world.reader.rows.append(_claim_at(at))
    for _ in range(5):
        world.run()
    assert _starts(world) == 0
    # The line was never put back for a second start.
    assert "ended_send" not in world.row("q-a")


def test_missing_claim_sends_nothing_twice_for_a_newer_end_of_a_run_nobody_claimed(
    world: _Pass,
) -> None:
    """The full reader ignores that end and the bounded one takes it; the last look keeps both checks."""
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.reader.rows = [
        _claim_at(sent_at + timedelta(seconds=30)),
        _terminal(sent_at + timedelta(seconds=60), "partial", ""),
    ]
    _until_verified(world)
    # No room until the claim and the first end have left the bounded reading: only the last look still sees them.
    _settings(world, 0)
    lookback = fill.load_queue_config(str(world.tmp_path))["bounds"][
        "claim_lookback_seconds"
    ]
    world.run(int(lookback) + 600)
    newer = _row(
        "TERMINAL",
        "q-a",
        world.clock[0] + timedelta(seconds=1),
        " | run=other | outcome=done",
    )
    world.reader.rows.append(newer)
    _settings(world, 500)
    for _ in range(4):
        world.run()
    assert _starts(world) == 0


def test_missing_claim_sends_nothing_twice_for_a_second_proof_of_the_same_instant(
    world: _Pass,
) -> None:
    sent_at = _refused_start(world)
    world.run(0)
    world.reader.rows.append(
        _row(
            "STATUS",
            "q-a",
            sent_at + timedelta(seconds=30),
            " | status=intake-refused | host=none | exit=2",
        )
    )
    for _ in range(5):
        world.run()
    assert _starts(world) == 0


def _settings(world: _Pass, running: int) -> None:
    path = world.tmp_path / "settings.json"
    path.write_text(
        lane_queue.ModelLaneQueueSettings(
            max_running_lanes=running,
            runner="/runner.py",
            place_flags=("--parent", "p"),
            secret_folder="/folder",
            secret_names=(),
        ).model_dump_json()
    )
    from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import _run

    assert (
        _run(["queue-settings", "--file", str(path), *world.root], world.store, {}) == 0
    )


def test_missing_claim_sends_nothing_twice_for_a_line_kept_from_starting_past_the_lookback(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    _settings(world, 0)
    claimed_at = world.clock[0] + timedelta(seconds=1)
    world.reader.rows.append(_claim_at(claimed_at))
    lookback = fill.load_queue_config(str(world.tmp_path))["bounds"][
        "claim_lookback_seconds"
    ]
    world.run(int(lookback) + 600)
    _settings(world, 500)
    for _ in range(4):
        world.run()
    # One start in all: the first. The claim is read by the last look, from the covered mark on.
    assert _starts(world) == 0


def test_missing_claim_sends_nothing_twice_for_a_verified_line_a_full_host_released(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    answers = [(75, "NOT-PLACED exit=75")]
    world.monkeypatch.setattr(
        fill,
        "runner_placer",
        lambda *_: (
            lambda line: (
                world.started.append((line.lane, len(world.reader.asked)))
                or answers.pop(0)
                if answers
                else world.started.append((line.lane, len(world.reader.asked)))
                or (0, f"PLACED lane={line.lane}")
            )
        ),
    )
    world.run()
    row = world.row("q-a")
    # The runner refused at once: nothing of the second start is counted and the line still waits for it.
    assert (row["state"], row.get("host_state_ends", 0)) == ("released", 0)
    assert row["second"]["ground"] == "refused"
    asked = len(world.reader.asked)
    world.run(3600)
    assert len(world.reader.asked) > asked
    assert _starts(world) == 2
    assert world.row("q-a")["host_state_ends"] == 1


def test_missing_claim_sends_nothing_twice_and_a_refused_second_start_with_a_claim_stays(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    world.monkeypatch.setattr(
        fill,
        "runner_placer",
        lambda *_: (
            lambda line: (
                world.started.append((line.lane, 0)) or (75, "NOT-PLACED exit=75")
            )
        ),
    )
    world.run()
    world.reader.rows.append(_claim_at(world.clock[0] + timedelta(seconds=1)))
    for _ in range(4):
        world.run(3600)
    assert _starts(world) == 1


def test_missing_claim_sends_nothing_twice_and_a_first_start_takes_the_only_place(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    _settings(world, 1)
    world.add("q-new", 999)
    # A last look that would use up the step: the new line has the place and starts.
    world.reader.cost = 100000
    world.run()
    assert [lane for lane, _ in world.started] == ["q-new"]


def test_missing_claim_sends_nothing_twice_and_first_starts_are_launched_first(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    # The plan step leased the second start and was repeated, after a first start had arrived.
    world.clock[0] += timedelta(seconds=600)
    assert world.plan().take == ("q-a",)
    world.add("q-new", 999)
    plan = world.plan()
    assert plan.take == ("q-new", "q-a")
    world.place(plan)
    assert sorted(lane for lane, _ in world.started) == ["q-a", "q-new"]


def test_missing_claim_sends_nothing_twice_when_the_last_look_runs_out_of_time(
    world: _Pass,
) -> None:
    _refused_start(world)
    _until_verified(world)
    world.reader.cost = 100000
    world.run()
    assert world.started == []
    row = world.row("q-a")
    assert (row["start"], row.get("host_state_ends", 0)) == ("unresolved", 0)
    world.reader.cost = 0
    world.run()
    world.run()
    assert _starts(world) == 1


def test_missing_claim_sends_nothing_twice_and_only_one_placer_launches() -> None:
    """Both past their last look before either records the launch: one conditional write succeeds."""
    at = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    store = InMemoryFloorStateStore()
    clock = [at]
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: clock[0], lease_ttl_seconds=600
    )
    queue.enqueue_documents({"q-a": "q-a\tOMN-1\tomnimarket\tlab\t-\tbrief\tsonnet"})
    assert queue.lease("q-a", "first")
    assert queue.mark_started("q-a", "first")
    assert queue.complete("q-a", "first")
    assert queue.mark_second(
        "q-a",
        1,
        {"ground": "failed", "at": at.isoformat(), "code": 75, "said": "full"},
    )
    assert queue.dispose(
        "q-a", 1, state=queue.state_released, reason="never-started", restarts=1
    )
    assert queue.lease("q-a", "first")
    clock[0] = at + timedelta(seconds=601)
    assert queue.lease("q-a", "second")
    written = [queue.mark_started("q-a", placer) for placer in ("first", "second")]
    assert written == [False, True]
    assert not queue.mark_started("q-a", "second")
    row = queue.row("q-a") or {}
    assert (row["send_no"], row["restarts"]) == (2, 1)


class _RefusingWrites(InMemoryFloorStateStore):
    """Refuses the writes of a stored reading that ``refused`` names."""

    def __init__(self) -> None:
        super().__init__()
        self.refused: Callable[[str, str], bool] = lambda _key, _payload: False

    def compare_and_set(self, key: str, *args: Any) -> bool:
        if key.startswith("workqueue:reading:") and self.refused(key, str(args[-1])):
            return False
        return bool(super().compare_and_set(key, *args))


def test_missing_claim_sends_nothing_twice_when_a_row_write_is_not_saved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RefusingWrites()
    world = _Pass(tmp_path, monkeypatch, capsys, store=store)
    _refused_start(world)
    world.run(0)
    upto = world.queue.readings(["q-a"])["q-a"]["upto"]
    world.reader.rows.append(_claim_at(world.clock[0] + timedelta(seconds=1)))
    store.refused = lambda _key, payload: "CLAIM" in payload
    world.run()
    # The claim was read and not kept, so the reading does not reach past it.
    assert world.queue.readings(["q-a"])["q-a"]["upto"] == upto
    assert _starts(world) == 0


def test_missing_claim_sends_nothing_twice_and_a_refused_turn_starves_nobody(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store = _RefusingWrites()
    world = _Pass(tmp_path, monkeypatch, capsys, cost=300, store=store)
    loaded = fill.load_queue_config(str(tmp_path))
    # A request that may outlast what is left of the step.
    loaded["lane_rows"]["timeout_seconds"] = 1000
    monkeypatch.setattr(fill, "load_queue_config", lambda _root: loaded)
    for n in range(150):
        world.sent(f"q-{n:03d}", 1000 + n, timedelta(hours=1, seconds=150 - n))
    store.refused = lambda key, _payload: int(key.rsplit("-", 1)[-1]) < 100
    for _ in range(3):
        world.run()
    assert world.queue.readings(["q-149"])["q-149"]["upto"]


def test_missing_claim_sends_nothing_twice_for_a_row_twice_on_one_page(
    world: _Pass,
) -> None:
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    row = _row("STATUS", "q-a", sent_at + timedelta(seconds=30), _NO_HOST)
    world.reader.rows = [row, row]
    world.run(0)
    assert not world.queue.readings(["q-a"]).get("q-a", {}).get("upto")


def test_missing_claim_sends_nothing_twice_with_a_claim_of_a_send_of_the_same_time(
    world: _Pass,
) -> None:
    at = world.sent("q-a", 1, timedelta(hours=1))
    world.reader.rows = [_claim_at(at + timedelta(seconds=30))]
    world.run(0)
    assert world.queue.readings(["q-a"])["q-a"]["rows"]
    queue = world.queue
    now = world.clock[0]
    # The line is sent again at the very same time: the first send's claim is not the second one's.
    assert queue.reopen("q-a", "crashed")
    world.clock[0] = at
    assert queue.lease("q-a", "again")
    assert queue.clear_started("q-a", "again")
    assert queue.mark_started("q-a", "again")
    assert queue.complete("q-a", "again")
    world.clock[0] = now
    assert stored_reader(queue)({"q-a": at}) == {}


@pytest.mark.parametrize("refused", ["the-rows", "every-write"])
def test_missing_claim_sends_nothing_twice_and_an_unsaved_reading_gives_no_verdict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refused: str,
) -> None:
    store = _RefusingWrites()
    world = _Pass(tmp_path, monkeypatch, capsys, store=store)
    sent_at = _refused_start(world)
    other = world.sent("q-other", 2, timedelta(hours=1))
    world.run(0)
    assert stored_reader(world.queue)({"q-a": sent_at})
    # A later claim is read and cannot be saved; in the second case nothing of that send can be written at all.
    world.reader.rows.append(_claim_at(world.clock[0] + timedelta(seconds=1)))
    store.refused = lambda key, payload: (
        key.endswith(":q-a") and (refused == "every-write" or "CLAIM" in payload)
    )
    world.run()
    # A restart keeps nothing in memory: a queue made anew over the same store answers the same.
    again = HandlerFloorFillWorkQueue(
        store=store, now=lambda: world.clock[0], lease_ttl_seconds=600
    )
    assert stored_reader(again)({"q-a": sent_at}) == {}
    # A fault on one send leaves the other one usable.
    assert stored_reader(again)({"q-other": other})
    # A later complete reading gives the verdict back, with the claim in it.
    store.refused = lambda _key, _payload: False
    world.reader.rows.append(_claim_at(world.clock[0] + timedelta(seconds=1), "r2"))
    world.run()
    assert _starts(world) == 0
