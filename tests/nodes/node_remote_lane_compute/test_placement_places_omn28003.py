# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One lease per place of a host, shared by every launcher that reads the same store (OMN-28003)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier, Event

import pytest
import yaml
from omnibase_spi.contracts.services import (
    ModelLaneHostPoolReading,
    ModelLaneHostPoolSnapshot,
)

from omnimarket.models.lane_place.model_lane_place import (
    EnumLanePlaceOperation,
    ModelLanePlaceRequest,
    ModelLanePlaceResult,
)
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    END_MARK,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ModelStateRead,
    ProtocolFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_places import (
    HandlerQueuePlaces,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.local_lane_reader import (
    CONTRACT_PATH,
    LocalLaneReader,
)
from omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_guard_host import (
    unit_name,
)
from omnimarket.nodes.node_lane_place_effect.handlers.handler_lane_place import (
    HandlerLanePlace,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start import (
    HandlerRemoteLaneStart,
    LeasedPlacement,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.lane_start_fixtures import (
    Rig,
    request,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_lane_lease_omn24049 import (
    _line,
)

pytestmark = pytest.mark.unit
T0 = datetime(2026, 12, 31, 4, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.at = T0

    def __call__(self) -> datetime:
        return self.at


class _Places:
    """The place node's handler over one store and one clock, as a launcher's wiring binds them."""

    def __init__(
        self, open_store: Callable[[], ProtocolFloorStateStore | None], clock: _Clock
    ) -> None:
        self.open_store = open_store
        self.clock = clock

    def handle(self, request: ModelLanePlaceRequest) -> ModelLanePlaceResult:
        return HandlerLanePlace().judge(
            request, open_store=self.open_store, now=self.clock
        )


def _handler(store: ProtocolFloorStateStore | None, clock: _Clock) -> _Places:
    return _Places(lambda: store, clock)


def _ask(
    handler: _Places,
    operation: str,
    holder: str = "",
    *,
    host: str = "h",
    slots: int = 1,
    cap: int = 4,
    placed: int = 3,
) -> ModelLanePlaceResult:
    return handler.handle(
        ModelLanePlaceRequest(
            operation=EnumLanePlaceOperation(operation),
            holder=holder,
            host=host,
            slots=slots,
            cap=cap,
            placed=placed,
            lease_seconds=3600,
        )
    )


def test_placement_picks_free_place_one_lease_for_the_last_place() -> None:
    clock = _Clock()
    store = InMemoryFloorStateStore()
    first, second = _handler(store, clock), _handler(store, clock)
    took = _ask(first, "take", "one")
    refused = _ask(second, "take", "two")
    assert (took.taken, refused.taken, refused.room) == (True, False, 0)


def test_placement_picks_free_place_under_the_same_instant() -> None:
    """Both launchers read the row before either writes it; the conditional write lets one through."""
    clock = _Clock()
    store = InMemoryFloorStateStore()
    both_read = Barrier(2, timeout=10)

    class _Together:
        def __init__(self) -> None:
            self.waited = False

        def load(self, key: str) -> ModelStateRead:
            read = store.load(key)
            if not self.waited:
                self.waited = True
                both_read.wait()
            return read

        def compare_and_set(
            self, key: str, expected_version: int, new_version: int, payload: str
        ) -> bool:
            return store.compare_and_set(key, expected_version, new_version, payload)

    handlers = [_handler(_Together(), clock), _handler(_Together(), clock)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        answers = list(
            pool.map(
                lambda pair: _ask(pair[1], "take", str(pair[0])), enumerate(handlers)
            )
        )
    assert sorted(a.taken for a in answers) == [False, True]


def test_placement_picks_free_place_again_after_release() -> None:
    clock = _Clock()
    handler = _handler(InMemoryFloorStateStore(), clock)
    took = _ask(handler, "take", "one")
    _ask(handler, "release", "one")
    again = _ask(handler, "take", "two")
    assert (took.taken, again.taken) == (True, True)


def test_placement_picks_free_place_counts_a_young_lease_on_top_of_the_reading() -> (
    None
):
    clock = _Clock()
    handler = _handler(InMemoryFloorStateStore(), clock)
    took = _ask(handler, "take", "one", slots=2, placed=2)
    clock.at = T0 + timedelta(seconds=599)
    inside = _ask(handler, "read", slots=2, placed=2)
    clock.at = T0 + timedelta(seconds=601)
    outside = _ask(handler, "read", slots=2, placed=2)
    assert (took.taken, inside.room, outside.room) == (True, 1, 2)


def test_placement_picks_free_place_never_leases_past_the_cap() -> None:
    clock = _Clock()
    handler = _handler(InMemoryFloorStateStore(), clock)
    taken = []
    for n in range(4):
        clock.at = T0 + timedelta(hours=0, minutes=11 * n)
        taken.append(_ask(handler, "take", f"l{n}", slots=2, cap=2, placed=0).taken)
    assert taken == [True, True, False, False]


def test_placement_picks_free_place_under_the_cap_not_only_the_slots() -> None:
    handler = _handler(InMemoryFloorStateStore(), _Clock())
    full = _ask(handler, "read", slots=3, cap=4, placed=4)
    uncapped = _ask(handler, "read", slots=3, cap=0, placed=9)
    assert (full.room, uncapped.room) == (0, 3)


def test_placement_picks_free_place_lapsed_lease_frees_the_place() -> None:
    clock = _Clock()
    handler = _handler(InMemoryFloorStateStore(), clock)
    took = _ask(handler, "take", "one", slots=1, cap=1, placed=0)
    clock.at = T0 + timedelta(seconds=3601)
    again = _ask(handler, "take", "two", slots=1, cap=1, placed=0)
    assert (took.taken, again.taken) == (True, True)


def _broken() -> ProtocolFloorStateStore:
    raise FloorFillUnreadableError("store-unreachable")


def test_placement_picks_free_place_takes_nothing_from_an_unreadable_store() -> None:
    handler = _Places(_broken, _Clock())
    answer = _ask(handler, "take", "one")
    assert (answer.taken, answer.room) == (False, 0)
    assert "store-unreachable" in answer.unreadable


def test_placement_picks_free_place_from_the_reading_where_no_store_is_declared() -> (
    None
):
    handler = _handler(None, _Clock())
    full = _ask(handler, "take", "one", slots=0, placed=4)
    free = _ask(handler, "take", "one")
    assert (full.taken, free.taken) == (False, True)


def _pool(**free: int) -> ModelLaneHostPoolSnapshot:
    return ModelLaneHostPoolSnapshot(
        readings=tuple(
            ModelLaneHostPoolReading(
                name=name,
                target=name,
                engines=("claude_sonnet",),
                lane_slots=slots,
                lane_cap=4,
                rank_free=4.0,
                mem_avail_gb=16.0,
            )
            for name, slots in free.items()
        )
    )


def _start(
    folder: Path,
    pool: ModelLaneHostPoolSnapshot,
    places: _Places,
    *,
    lane: str = "floor-alpha-a1",
    launcher: str = "launcher-a",
    **rig: bool,
) -> tuple[Rig, HandlerRemoteLaneStart]:
    """One launcher: the orchestrator rig with the leased placement, run through the node's handler."""
    built = Rig(folder, pool=pool, **rig)
    built.orchestrator.placement = LeasedPlacement(
        built.orchestrator.placement,
        HandlerLanePlace(),
        open_store=places.open_store,
        now=places.clock,
        lease_seconds=3600,
        lane=lane,
        launcher=launcher,
    )
    return built, HandlerRemoteLaneStart(lambda _request: built.orchestrator)


def _two_launchers_at_once(
    tmp_path: Path, pool: ModelLaneHostPoolSnapshot
) -> list[tuple[int, list[str]]]:
    """Two launchers, one reading, one store: both read the room before either takes a place, and a launcher
    that claimed keeps its engine running until the other has finished choosing."""
    store = InMemoryFloorStateStore()
    both_read = Barrier(2, timeout=10)
    finished = [Event(), Event()]

    class _Together:
        def __init__(self) -> None:
            self.waited = False

        def load(self, key: str) -> ModelStateRead:
            read = store.load(key)
            if not self.waited:
                self.waited = True
                both_read.wait()
            return read

        def compare_and_set(
            self, key: str, expected_version: int, new_version: int, payload: str
        ) -> bool:
            return store.compare_and_set(key, expected_version, new_version, payload)

    def launch(number: int) -> tuple[int, list[str]]:
        folder = tmp_path / str(number)
        folder.mkdir()
        rig, launcher = _start(folder, pool, _handler(_Together(), _Clock()))
        printed = rig.printed.append

        def echo(line: str) -> None:
            printed(line)
            if line.startswith("CLAIM "):
                finished[1 - number].wait(10)

        rig.orchestrator._echo = echo
        try:
            answer = launcher.handle(request(lane=f"lane-{number}"))
        finally:
            finished[number].set()
        hosts = [r for r in rig.printed if r.startswith("placed ")]
        return answer.exit_code, hosts if rig.ledger_rows("CLAIM") else []

    with ThreadPoolExecutor(max_workers=2) as pool_of_two:
        return list(pool_of_two.map(launch, (0, 1)))


def test_placement_picks_free_place_two_launchers_one_place(tmp_path: Path) -> None:
    answers = _two_launchers_at_once(tmp_path, _pool(full=0, free=1))
    claimed = [hosts for _, hosts in answers if hosts]
    assert len(claimed) == 1
    assert "host=free " in claimed[0][-1]
    assert [code for code, hosts in answers if not hosts] == [75]


def test_placement_picks_free_place_two_launchers_two_hosts(tmp_path: Path) -> None:
    answers = _two_launchers_at_once(tmp_path, _pool(full=0, one=1, other=1))
    hosts = sorted(lines[-1].split("host=")[1].split()[0] for _, lines in answers)
    assert hosts == ["one", "other"]


def test_placement_picks_free_place_after_the_lane_ended(tmp_path: Path) -> None:
    store = InMemoryFloorStateStore()
    claims = []
    for number in (0, 1):
        folder = tmp_path / str(number)
        folder.mkdir()
        rig, launcher = _start(folder, _pool(free=1), _handler(store, _Clock()))
        launcher.handle(request(lane=f"lane-{number}"))
        claims.append(len(rig.ledger_rows("CLAIM")))
    assert claims == [1, 1]


def test_placement_picks_free_place_given_back_when_the_claim_is_refused(
    tmp_path: Path,
) -> None:
    places = _handler(InMemoryFloorStateStore(), _Clock())
    _rig, launcher = _start(tmp_path, _pool(free=1), places, refuse_ledger=True)
    code = launcher.handle(request()).exit_code
    after = _ask(places, "read", host="free", placed=0)
    assert (code, after.room) == (70, 1)


def test_placement_picks_free_place_refuses_the_start_without_the_store(
    tmp_path: Path,
) -> None:
    places = _Places(_broken, _Clock())
    rig, launcher = _start(tmp_path, _pool(free=1), places)
    code = launcher.handle(request()).exit_code
    said = "\n".join(rig.printed)
    assert (code, rig.ledger_rows("CLAIM"), rig.host_calls()) == (75, [], [])
    assert "places-unreadable" in said


_CHANGE = "omnimarket#7"
_FULL = "c" * 40


@pytest.mark.parametrize(
    "said",
    [
        "ACCEPT: AC5 second-lane acceptance recorded and pushed; draft, not handed off",
        "REFUSE AC6 second reading: three planted faults leave the tests green",
        "Refused at 1df6e6718b; nothing pushed",
        "Accepted at 8613bdb1df, acceptance recorded, draft, nothing installed",
        "AC1 accepted as second reader, draft kept, waits for the ready list; AC2 open",
        "done, waits for the ready list; second reading ACCEPT for AC1 recorded and pushed",
        "done, waits for the ready list: AC27 accepted on the second reading, draft kept",
        "AC10 and AC12 accepted, draft kept, done, waits for the ready list",
        "Reading REFUSED: a fault stays green; no push",
        "Reading of omnimarket#7 ends refused on one ground; nothing pushed",
        "verdict REFUSE on one green fault, nothing pushed",
        "AC54 second reading of omnimarket#7: ACCEPT, nothing pushed",
        "reading done: refused, evidence job fails its merge base control",
        "second reading done: accepted, draft kept; 7 files not run, no test place",
        "Draft accepted at this head; still draft, nothing marked",
        "READY-FOR-MARK sent: accepted at that head for AC44",
    ],
)
def test_finished_reading_ends_line_for_the_words_readers_write(said: str) -> None:
    cells = {"outcome": "done", "pr": _CHANGE, "head": _FULL}
    raw = f"2026-12-31T00:00:00Z | TERMINAL | lane=x | outcome=done | {said}"
    assert HandlerQueuePlaces.finished_reading(cells, raw) == (_CHANGE, _FULL)


@pytest.mark.parametrize(
    "said",
    [
        "Second reading not done: no test place",
        "Second read was not finished before the time box",
        "Reading not done; nothing judged",
        "Refused at 1df6e6718b, ground repaired at 8613bdb1df, a further reader is owed",
        "Draft stays open; waits for a second reader. AC1 delivered",
        "repaired every ground of the second reading that refused the head; pushed",
        "architecture check of omnimarket#7 refused 5 files; moved them",
        "omnimarket#7 repaired and joined with dev, still draft, second reader owed",
        "Writer: the pull request stays a draft",
    ],
)
def test_finished_reading_ends_line_never_without_a_finished_reading(said: str) -> None:
    cells = {"outcome": "done", "pr": _CHANGE, "head": _FULL}
    raw = f"2026-12-31T00:00:00Z | TERMINAL | lane=x | outcome=done | {said}"
    assert HandlerQueuePlaces.finished_reading(cells, raw) is None


def test_finished_reading_ends_line_that_names_a_short_head() -> None:
    places = HandlerQueuePlaces()
    short = _line("q", f"second-lane-pr={_CHANGE}\\nhead={_FULL[:8]}", _CHANGE)
    both = _line(
        "q", f"second-lane-pr={_CHANGE}\\nhead={_FULL[:8]}\\nhead={_FULL}", _CHANGE
    )
    for document in (short, both):
        assert places.finished_reading_reason(
            document, {(_CHANGE, _FULL)}, END_MARK
        ) == (f"reading-finished: {_CHANGE} at {_FULL}")
    # Two read heads start with the short one: it names neither, so the line runs.
    twins = {(_CHANGE, _FULL), (_CHANGE, _FULL[:8] + "d" * 32)}
    assert places.finished_reading_reason(short, twins, END_MARK) is None
    assert (
        places.finished_reading_reason(short, {(_CHANGE, "e" * 40)}, END_MARK) is None
    )


def _waiting(
    handler: _Places, operation: str, launcher: str, lane: str = "q-next"
) -> ModelLanePlaceResult:
    return handler.handle(
        ModelLanePlaceRequest(
            operation=EnumLanePlaceOperation(operation),
            lane=lane,
            launcher=launcher,
            lease_seconds=3600,
        )
    )


def test_placement_picks_free_place_waiting_entry_is_seen_from_another_launching_host() -> (
    None
):
    clock = _Clock()
    store = InMemoryFloorStateStore()
    first, second = _handler(store, clock), _handler(store, clock)
    assert _waiting(first, "wait", "launcher-a").taken
    assert _waiting(second, "waiting", "launcher-b").waiting_on == "launcher-a"
    assert _waiting(first, "waiting", "launcher-a").waiting_on == ""
    assert _waiting(second, "waiting", "launcher-b", lane="q-other").waiting_on == ""
    # The second launching host neither takes the entry over nor removes it.
    refused = _waiting(second, "wait", "launcher-b")
    assert (refused.taken, refused.waiting_on) == (False, "launcher-a")
    _waiting(second, "clear", "launcher-b")
    assert _waiting(second, "waiting", "launcher-b").waiting_on == "launcher-a"
    _waiting(first, "clear", "launcher-a")
    assert _waiting(second, "waiting", "launcher-b").waiting_on == ""


def test_placement_picks_free_place_waiting_entry_lapses() -> None:
    clock = _Clock()
    handler = _handler(InMemoryFloorStateStore(), clock)
    _waiting(handler, "wait", "launcher-a")
    clock.at += timedelta(seconds=3601)
    assert _waiting(handler, "waiting", "launcher-b").waiting_on == ""


@pytest.mark.parametrize(("launcher", "claims"), [("launcher-b", 0), ("launcher-a", 1)])
def test_placement_picks_free_place_start_holds_back_from_another_hosts_waiting_lane(
    tmp_path: Path, launcher: str, claims: int
) -> None:
    places = _handler(InMemoryFloorStateStore(), _Clock())
    _waiting(places, "wait", "launcher-a", lane="floor-alpha-a1")
    rig, start = _start(tmp_path, _pool(free=1), places, launcher=launcher)
    code = start.handle(request()).exit_code
    assert len(rig.ledger_rows("CLAIM")) == claims
    assert (code == 75) is (claims == 0)
    assert ("lane-waiting" in "\n".join(rig.printed)) is (claims == 0)
    # A start of the waiting launcher's own lane takes its entry out.
    if claims:
        assert (
            _waiting(places, "waiting", "launcher-b", "floor-alpha-a1").waiting_on == ""
        )


def test_placement_picks_free_place_waiting_refuses_without_the_store() -> None:
    places = _Places(_broken, _Clock())
    answer = _waiting(places, "waiting", "launcher-b")
    assert "store-unreachable" in answer.unreadable


@dataclass(frozen=True)
class _Listed:
    stdout: str
    returncode: int = 0


def test_placement_picks_free_place_does_not_count_a_test_unit_as_a_lane() -> None:
    """A lane and its own test run stand on one host: the test unit has its own name part and takes no lane place."""
    lane_unit = unit_name("q-next", "rlane-q-next-a1b2c3")
    test_unit = unit_name("q-next", "lab-d4e5f6")
    capacity = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))["capacity"]
    listed = "".join(
        f"{u}.scope loaded active running d\n" for u in (lane_unit, test_unit)
    )
    reader = LocalLaneReader(
        capacity["lane_scope_command"],
        capacity["lane_scope_pattern"],
        capacity["lane_scope_timeout_seconds"],
        run=lambda *_args, **_kwargs: _Listed(listed),
    )
    assert (lane_unit, test_unit) == (
        "onexlane-q-next-a1b2c3",
        "onexlane-q-next-lab-d4e5f6",
    )
    assert reader.read() == ["q-next"]
