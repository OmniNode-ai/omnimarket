# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: placing does not wait for the reading of the record by lane name.

The plan step judges what the queue already stores. A reading step runs after the place step, ends by one deadline,
keeps the rows it read with each send and takes the lanes in turn.
"""

from __future__ import annotations

import json
import random
import subprocess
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
from tests.nodes.node_lab_fill_temporal_effect.test_lane_queue_fill import (
    _claim,
    _run,
    _terminal,
)
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    _line,
)

pytestmark = pytest.mark.unit

_REAL_RUN = subprocess.run


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _row(kind: str, lane: str, at: datetime, more: str = "") -> dict[str, str]:
    return {
        "row_type": kind,
        "row_lane": lane,
        "raw_row": f"{_stamp(at)} | {kind} | lane={lane}{more}",
    }


class _Reader:
    """The read command, on a clock of its own: a request by lane name takes ``cost`` seconds or is ended."""

    def __init__(self, clock: list[datetime], cost: float = 0) -> None:
        self.clock = clock
        self.cost = cost
        self.rows: list[dict[str, str]] = []
        #: Each request by lane name: when it was begun, the seconds it was given, the query.
        self.asked: list[tuple[datetime, float, dict[str, Any]]] = []
        self.cost_of: Callable[[dict[str, Any]], float] = lambda _query: self.cost

    def __call__(
        self, argv: list[str], *args: Any, **more: Any
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] != "read":
            return _REAL_RUN(argv, *args, **more)
        query = json.loads(more["input"])
        rows = [
            row
            for row in self.rows
            if query["since"] <= row["raw_row"].split(" | ")[0] <= query["until"]
            and ("lanes" not in query or row["row_lane"] in query["lanes"])
            and row["row_type"] in query.get("kinds", [row["row_type"]])
        ]
        if "lanes" in query:
            limit = float(more["timeout"])
            self.asked.append((self.clock[0], limit, query))
            cost = self.cost_of(query)
            if cost > limit:
                self.clock[0] += timedelta(seconds=limit)
                raise subprocess.TimeoutExpired(argv, limit)
            self.clock[0] += timedelta(seconds=cost)
        answer: dict[str, Any] = {
            "status": "ok",
            "truncated": False,
            "matched": len(rows),
            "window_since": query.get("since"),
            "window_until": query.get("until"),
        }
        size = int(query.get("page_size", len(rows) or 1))
        at = int(query.get("cursor", 0))
        answer["rows"] = rows[at : at + size]
        answer["next_cursor"] = str(at + size) if at + size < len(rows) else None
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")


class _Pass:
    """The queue verbs of the schedule over a store in memory: queue-plan, then queue-place."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        *,
        cost: float = 0,
        store: InMemoryFloorStateStore | None = None,
    ) -> None:
        self.tmp_path, self.monkeypatch, self.capsys = tmp_path, monkeypatch, capsys
        # A clock of its own, at noon: what a test sends and reads lies on the same days at every hour it is run.
        self.clock = [datetime(2026, 12, 20, 12, 0, tzinfo=UTC)]
        clock = self.clock

        class _Clock(datetime):
            @staticmethod
            def now(tz: Any = None) -> datetime:
                return clock[0].astimezone(tz or UTC)

        self.reader = _Reader(clock, cost)
        monkeypatch.setattr(subprocess, "run", self.reader)
        monkeypatch.setattr(fill, "datetime", _Clock)
        self.store = store or InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: clock[0], lease_ttl_seconds=600
        )
        #: Each start: the lane and the reads by name begun before it.
        self.started: list[tuple[str, int]] = []

        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            self.started.append((line.lane, len(self.reader.asked)))
            return 0, f"PLACED lane={line.lane}"

        monkeypatch.setattr(fill, "runner_placer", lambda *_: place)
        monkeypatch.setattr(fill, "store_secrets", lambda *_: {})
        for name in ("already_met_reader", "empty_endings_reader", "resend_reader"):
            monkeypatch.setattr(fill, name, lambda *_: None)
        settings = tmp_path / "settings.json"
        settings.write_text(
            lane_queue.ModelLaneQueueSettings(
                max_running_lanes=500,
                runner="/runner.py",
                place_flags=("--parent", "p"),
                secret_folder="/folder",
                secret_names=(),
            ).model_dump_json()
        )
        self.root = ["--registry-root", str(tmp_path)]
        assert (
            _run(
                ["queue-settings", "--file", str(settings), *self.root], self.store, {}
            )
            == 0
        )

    def add(self, lane: str, ticket: int) -> None:
        self.queue.enqueue_documents(lane_queue.read_lines(_line(lane, ticket)))

    def sent(self, lane: str, ticket: int, ago: timedelta) -> datetime:
        """A numbered send made ``ago``, closed as placed, with no claim read."""
        self.add(lane, ticket)
        now = self.clock[0]
        self.clock[0] = now - ago
        assert self.queue.lease(lane, "old-run")
        assert self.queue.mark_started(lane, "old-run")
        assert self.queue.complete(lane, "old-run")
        self.clock[0] = now
        return now - ago

    def row(self, lane: str) -> dict[str, Any]:
        return self.queue.row(lane) or {}

    def plan(self) -> lane_queue.ModelLaneQueuePlan:
        stamp = _stamp(self.clock[0])
        environ = {
            "ONEX_LEDGER_BUS_READ_COMMAND": "read",
            fill.ENV_STEP_KEY: f"lane-queue-fill-every-10m-run-{stamp}/plan",
        }
        self.environ = environ
        self.capsys.readouterr()
        assert _run(["queue-plan", *self.root], self.store, environ) == 0
        return lane_queue.ModelLaneQueuePlan.model_validate_json(
            self.capsys.readouterr().out.strip().splitlines()[-1]
        )

    def place(self, plan: lane_queue.ModelLaneQueuePlan) -> None:
        self.monkeypatch.setattr(
            "sys.stdin", __import__("io").StringIO(plan.model_dump_json())
        )
        assert _run(["queue-place", *self.root], self.store, self.environ) == 0

    def run(self, seconds: int = 600) -> None:
        """One pass, ``seconds`` after the last one ended."""
        self.clock[0] += timedelta(seconds=seconds)
        self.place(self.plan())


def _days_apart(world: _Pass, count: int, days: int) -> None:
    for n in range(count):
        world.sent(f"q-{n:03d}", 1000 + n, timedelta(days=n % days, hours=1))


def test_missing_claim_sends_nothing_twice_and_a_slow_reader_holds_back_no_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys, cost=44)
    _days_apart(world, 87, 30)
    world.add("q-new", 999)
    began = world.clock[0]
    plan = world.plan()
    by_name_in_plan = len(world.reader.asked)
    world.place(plan)
    # The new job starts, and before the first read by name is begun.
    assert world.started == [("q-new", 0)]
    assert by_name_in_plan == 0
    assert world.reader.asked
    config = fill.load_queue_config(str(tmp_path))
    # One end for the step, the time of the last append before the activity's own limit; no request passes it.
    deadline = began + timedelta(
        seconds=int(config["activity_timeout_seconds"])
        - int(config["ledger_append"]["timeout_seconds"])
    )
    for at, limit, _query in world.reader.asked:
        assert at < deadline
        assert at + timedelta(seconds=limit) <= deadline
    assert world.clock[0] <= deadline
    assert all(int(world.row(f"q-{n:03d}").get("restarts", 0)) == 0 for n in range(87))


def test_missing_claim_sends_nothing_twice_and_a_claim_read_after_placing_counts_next(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.reader.rows = [_row("CLAIM", "q-a", sent_at + timedelta(seconds=30))]
    world.run(0)
    assert world.row("q-a")["start"] == "unresolved"
    world.run()
    assert world.row("q-a")["start"] == "started"
    assert [lane for lane, _ in world.started] == []


def test_missing_claim_sends_nothing_twice_when_the_second_page_is_slow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.add("q-new", 999)
    world.reader.rows = [
        _row("STATUS", "q-a", sent_at + timedelta(seconds=10), f" | n={n}")
        for n in range(3)
    ]
    world.reader.rows.append(_row("CLAIM", "q-a", sent_at + timedelta(seconds=30)))
    world.reader.cost_of = lambda query: 100000.0 if "cursor" in query else 1.0
    loaded = fill.load_queue_config(str(tmp_path))
    loaded["lane_rows"]["row_limit"] = 2
    monkeypatch.setattr(fill, "load_queue_config", lambda _root: loaded)
    world.run(0)
    assert world.started == [("q-new", 0)]
    assert any("cursor" in query for _, _, query in world.reader.asked)
    # The reading that was cut is no reading: nothing is concluded from the first page.
    world.run(1200)
    assert world.row("q-a")["start"] == "unresolved"
    assert [lane for lane, _ in world.started] == ["q-new"]


def test_missing_claim_sends_nothing_twice_and_reads_the_lanes_in_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys, cost=300)
    # The second part is begun with what the first left of the step, and is cut.
    loaded = fill.load_queue_config(str(tmp_path))
    # A request that may outlast what is left of the step.
    loaded["lane_rows"]["timeout_seconds"] = 1000
    monkeypatch.setattr(fill, "load_queue_config", lambda _root: loaded)
    for n in range(150):
        world.sent(f"q-{n:03d}", 1000 + n, timedelta(hours=1, seconds=150 - n))
    world.run(0)
    assert [len(query["lanes"]) for _, _, query in world.reader.asked] == [100, 50]
    assert world.queue.readings(["q-149"]) == {}
    world.reader.asked.clear()
    world.run()
    # The lanes the stopped step never reached are read before the first ones again.
    second = world.reader.asked[0][2]["lanes"]
    assert set(second) >= {f"q-{n:03d}" for n in range(100, 150)}
    assert world.queue.readings(["q-149"])["q-149"]["upto"]


def test_missing_claim_sends_nothing_twice_and_an_old_line_costs_no_more_each_pass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    world.sent("q-a", 1, timedelta(days=40))
    world.run(0)
    assert len(world.reader.asked) >= 40
    world.reader.asked.clear()
    world.run()
    assert 1 <= len(world.reader.asked) <= 2


def test_missing_claim_sends_nothing_twice_and_a_40_day_hold_is_repaired_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys, cost=40)
    sent_at = world.sent("q-a", 1, timedelta(days=40))
    world.reader.rows = [
        _row(
            "STATUS",
            "q-a",
            sent_at + timedelta(days=1),
            " | status=no-host | host=none | exit=75",
        )
    ]
    for _ in range(12):
        world.run()
    assert [lane for lane, _ in world.started] == ["q-a"]
    # The deadline was reached more than once on the way.
    assert len(world.reader.asked) >= 40


def test_missing_claim_sends_nothing_twice_and_an_end_after_the_first_mark_is_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys, cost=100)
    sent_at = world.sent("q-a", 1, timedelta(days=8))
    claim = _row("CLAIM", "q-a", sent_at + timedelta(seconds=30), " | run=r1")
    world.reader.rows = [claim]
    world.run(0)
    ended = world.clock[0] + timedelta(seconds=60)
    world.reader.rows = [claim, _row("TERMINAL", "q-a", ended, " | run=r1")]
    for _ in range(3):
        world.run()
    assert world.row("q-a")["start"] == "started"
    assert world.started == []


def test_missing_claim_sends_nothing_twice_for_a_proof_newer_than_the_stored_reading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    world.sent("q-a", 1, timedelta(hours=1))
    world.run(0)
    refused = world.clock[0] + timedelta(seconds=30)
    world.reader.rows = [
        _row("STATUS", "q-a", refused, " | status=no-host | host=none | exit=75")
    ]
    world.clock[0] += timedelta(seconds=600)
    # The plan's own bounded reading sees the refusal; the stored reading is older than it.
    plan = world.plan()
    assert "q-a" not in plan.take
    world.place(plan)
    world.run()
    world.run()
    assert [lane for lane, _ in world.started] == ["q-a"]


def test_missing_claim_sends_nothing_twice_with_the_rows_of_an_earlier_send(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    first = world.sent("q-a", 1, timedelta(hours=2))
    world.reader.rows = [_row("CLAIM", "q-a", first + timedelta(seconds=5))]
    world.run(0)
    queue = world.queue
    assert queue.readings(["q-a"])["q-a"]["rows"]
    # The line is sent again: what was stored of the earlier send is not used for it.
    assert queue.reopen("q-a", "crashed")
    assert queue.lease("q-a", "new-run")
    assert queue.clear_started("q-a", "new-run")
    assert queue.mark_started("q-a", "new-run")
    assert queue.complete("q-a", "new-run")
    world.reader.rows = []
    world.run()
    assert world.row("q-a")["send_no"] == 2
    world.run()
    assert queue.readings(["q-a"])["q-a"]["rows"] == {}
    assert world.row("q-a")["start"] == "unresolved"


class _Refusing(InMemoryFloorStateStore):
    """Refuses every write of a stored reading."""

    def compare_and_set(self, key: str, *args: Any) -> bool:
        if key.startswith("workqueue:reading:"):
            return False
        return bool(super().compare_and_set(key, *args))


def test_missing_claim_sends_nothing_twice_when_the_store_refuses_to_save(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys, store=_Refusing())
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.add("q-new", 999)
    world.reader.rows = [_row("CLAIM", "q-a", sent_at + timedelta(seconds=30))]
    world.run(0)
    world.run()
    assert [lane for lane, _ in world.started] == ["q-new"]
    assert world.row("q-a")["start"] == "unresolved"


class _Between(InMemoryFloorStateStore):
    """Before the first write of a stored reading, another pass writes its own rows."""

    def __init__(self) -> None:
        super().__init__()
        self.then: Callable[[], None] | None = None

    def compare_and_set(self, key: str, *args: Any) -> bool:
        if key.startswith("workqueue:reading:") and self.then is not None:
            then, self.then = self.then, None
            then()
        return bool(super().compare_and_set(key, *args))


def test_missing_claim_sends_nothing_twice_and_two_passes_lose_no_row() -> None:
    store = _Between()
    at = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: at, lease_ttl_seconds=600
    )
    mine = _row("CLAIM", "q-a", at)
    theirs = _row("TERMINAL", "q-a", at + timedelta(seconds=1))
    store.then = lambda: queue.keep_reading("q-a", at.isoformat(), rows=[theirs])
    assert queue.keep_reading("q-a", at.isoformat(), rows=[mine], day="2026-12-20")
    kept = queue.readings(["q-a"])["q-a"]
    assert sorted(kept["rows"]) == sorted([mine["raw_row"], theirs["raw_row"]])
    assert kept["days"] == ["2026-12-20"]


@pytest.mark.parametrize("seed", range(25))
def test_missing_claim_sends_nothing_twice_and_stored_rows_read_as_the_whole_record(
    seed: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over any division of the reading into passes, pages and days, today's reader over the stored rows gives what it
    gives over the whole record. Every row is in the record by its own time."""
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
        read_sends,
        send_reading,
        stored_reader,
    )
    from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
        _end_identity,
    )

    rng = random.Random(seed)
    sent_at = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    record = []
    for n in range(rng.randint(1, 8)):
        kind = rng.choice(["CLAIM", "TERMINAL", "STATUS"])
        more = rng.choice(["", " | run=r1", " | run=r2"])
        if kind == "STATUS":
            more = f" | status=no-host | host=none | exit=75 | n={n}"
        at = sent_at + timedelta(seconds=rng.choice([1, 3600, 86400, 90000, 260000]))
        record.append(_row(kind, "q-a", at, more))
    # One row each: a read that hands one row twice is refused as a whole.
    record = list({row["raw_row"]: row for row in record}.values())
    clock = [sent_at]
    reader = _Reader(clock)
    monkeypatch.setattr(subprocess, "run", reader)
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: clock[0],
        lease_ttl_seconds=600,
    )
    config = {
        "command_env": "READ",
        "command_args": [],
        "timeout_seconds": 60,
        "row_limit": rng.choice([1, 2, 100]),
        "seal_seconds": 900,
    }

    def step(budget: int) -> None:
        reader.rows = [r for r in record if r["raw_row"][:20] <= _stamp(clock[0])]
        read_sends(
            queue,
            {"q-a": sent_at},
            config,
            {"READ": "read"},
            lambda: clock[0],
            clock[0] + timedelta(seconds=budget),
        )

    for _ in range(12):
        clock[0] += timedelta(seconds=rng.randint(600, 40000))
        reader.cost = rng.choice([1, 20])
        step(rng.choice([5, 30, 500]))
    clock[0] = max(clock[0], sent_at + timedelta(days=4)) + timedelta(hours=1)
    reader.cost = 0
    step(500)
    found = stored_reader(queue)({"q-a": sent_at})["q-a"]
    whole = send_reading(sent_at, record, end_kind=_end_identity)
    assert whole is not None
    assert found.model_copy(update={"upto": None}) == whole


def _read_twice(
    monkeypatch: pytest.MonkeyPatch,
    first: list[dict[str, str]],
    second: list[dict[str, str]],
    later: timedelta = timedelta(days=1),
) -> Any:
    """What the stored rows of two reading passes, ``later`` apart, say of a send of q-a."""
    from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_record_reading import (
        read_sends,
        stored_reader,
    )

    clock = [_SENT + timedelta(minutes=10)]
    reader = _Reader(clock)
    monkeypatch.setattr(subprocess, "run", reader)
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: clock[0],
        lease_ttl_seconds=600,
    )
    config = {
        "command_env": "READ",
        "command_args": [],
        "timeout_seconds": 60,
        "row_limit": 100,
        "seal_seconds": 900,
    }
    for rows, wait in ((first, timedelta()), (second, later)):
        clock[0] += wait
        reader.rows = rows
        read_sends(queue, {"q-a": _SENT}, config, {"READ": "read"}, lambda: clock[0])
    return stored_reader(queue)({"q-a": _SENT})["q-a"]


_SENT = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def test_missing_claim_sends_nothing_twice_two_runs_over_two_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claims = [
        _row("CLAIM", "q-a", _SENT + timedelta(minutes=1), " | run=r1"),
        _row("CLAIM", "q-a", _SENT + timedelta(minutes=2), " | run=r2"),
    ]
    end = _row("TERMINAL", "q-a", _SENT + timedelta(days=1), " | run=r1")
    found = _read_twice(monkeypatch, claims, [*claims, end])
    # The older run's end counts: it is tied to its claim, which only the stored rows of day one still hold.
    assert found.evidence.end_at == _SENT + timedelta(days=1)
    assert found.evidence.claim_at == _SENT + timedelta(minutes=2)


def test_missing_claim_sends_nothing_twice_an_unnamed_end_and_a_second_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    claim = _row("CLAIM", "q-a", _SENT + timedelta(minutes=1), " | run=r1")
    end = _row("TERMINAL", "q-a", _SENT + timedelta(minutes=5))
    late = _row("CLAIM", "q-a", _SENT + timedelta(minutes=3), " | run=r2")
    # The second claim is read after the end, within the day that is not read whole yet.
    found = _read_twice(
        monkeypatch, [claim, end], [claim, end, late], timedelta(minutes=10)
    )
    assert found.evidence.end_at is None


def test_missing_claim_sends_nothing_twice_two_proofs_of_one_instant_in_two_passes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    at = _SENT + timedelta(minutes=1)
    one = _row("STATUS", "q-a", at, " | status=no-host | host=none | exit=75")
    two = _row("STATUS", "q-a", at, " | status=intake-refused | host=none | exit=2")
    found = _read_twice(monkeypatch, [one], [two], timedelta(minutes=10))
    assert {proof.code for proof in found.proofs} == {75, 2}


def test_missing_claim_sends_nothing_twice_and_the_fill_tick_reads_after_placing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.nodes.node_lane_fill_tick_effect.test_held_job_is_reported_until_settled import (
        _World,
    )

    world = _World(tmp_path, answers=True)
    order: list[str] = []
    real = subprocess.run

    def run(argv: list[str], *args: Any, **more: Any) -> Any:
        if str(world.read) in argv and "lanes" in json.loads(more["input"]):
            order.append(f"read after {len(world.lab.sent)} sent")
        return real(argv, *args, **more)

    monkeypatch.setattr(subprocess, "run", run)
    world.run(0)
    # Every line is sent before the first read by name of the same pass, which keeps what it read.
    assert set(order) == {"read after 3 sent"}
    assert world.lab.queue.readings(["q-1"])["q-1"]["upto"]


def test_missing_claim_sends_nothing_twice_but_a_crash_is_acted_on_two_passes_later(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = _Pass(tmp_path, monkeypatch, capsys)
    sent_at = world.sent("q-a", 1, timedelta(hours=1))
    world.reader.rows = [
        _claim(sent_at + timedelta(seconds=30)),
        _terminal(sent_at + timedelta(seconds=60), "failed"),
    ]
    # The first pass keeps the lane for its reading step, the next judges the end and keeps it for the full
    # reading, and the third sends the line again.
    world.run(0)
    world.run()
    assert world.started == []
    world.run()
    assert [lane for lane, _ in world.started] == ["q-a"]
