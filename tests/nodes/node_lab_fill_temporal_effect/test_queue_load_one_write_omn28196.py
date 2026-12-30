# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load stores one job whole or not at all, whatever stalls, stops, claims or loads again while it runs."""

from __future__ import annotations

import argparse
import json
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    FloorFillUnreadableError,
    ModelStateChange,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_floor_fill_orchestrator.tests.support_sqlite_store import (
    SqliteFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_step_admission import (
    HandlerQueueStepAdmission,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_criteria_lines import (
    TicketFacts,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    delivers_of,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_step_admission import (
    ModelQueueStepAdmissionRequest,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_intake_continuation_delivers import (
    _Door,
)

pytestmark = pytest.mark.unit

LANE = "q-a"
TEXT_KEY = f"workqueue:document:{LANE}"
LIST_KEY = f"workqueue:document:@delivers/{LANE}"
AGE_KEY = f"workqueue:document:@loaded-at/{LANE}"
ROW_KEY = f"workqueue:lease:{LANE}"
CRITERIA = [
    "AC1: the wait polls the page state",
    "AC2: the round runs each step once",
    "AC3: the overlay names the file",
]
HELD = ("--held", "--reason", "wait", "--until", "2999-01-01T00:00:00Z")
CALLS = ("load", "load_many", "compare_and_set", "compare_and_set_many")
WRITES = ("compare_and_set", "compare_and_set_many")


class _Stopped(BaseException):
    """The loading process ends here: nothing after this call reaches the store."""


def _line(label: str) -> str:
    brief = "\\n".join(
        [
            "kind: code",
            "Read at: 2026-12-14T19:00:00Z",
            "ticket-criteria: OMN-1",
            *(f"> {c}" for c in CRITERIA),
            f"proves: {label}",
        ]
    )
    return f"{LANE}\tOMN-1\tomnimarket\tlab\tnone\t{brief}\tsonnet\n"


Doors = Callable[[], _Door]
Stores = Callable[[], Any]


@pytest.fixture
def new_store() -> Stores:
    """The store of every door; the PostgreSQL module of these cases binds this to a throw-away database."""
    return InMemoryFloorStateStore


@pytest.fixture
def doors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    new_store: Stores,
) -> Doors:
    """A new door over its own empty store on every call; the ticket reads and no lane has claimed."""
    facts = TicketFacts("Backlog", "\n".join(CRITERIA))
    monkeypatch.setattr(fill, "_ticket_reader", lambda *_: lambda _name: facts)
    empty = fill.ModelLaneRows(frozenset(), frozenset())
    monkeypatch.setattr(fill, "_recent_lanes", lambda *_: empty)
    made = iter(range(10_000))

    def door() -> _Door:
        root = tmp_path / str(next(made))
        root.mkdir()
        one = _Door(root, capsys)
        one.store = new_store()
        one.queue = HandlerFloorFillWorkQueue(
            store=one.store, now=one.queue._now, lease_ttl_seconds=600
        )
        one.watch("0" * 40)
        return one

    return door


def _hook(
    store: Any, names: tuple[str, ...], at: int, run: Callable[[], None]
) -> list[int]:
    """Run ``run`` just before the ``at``-th call of ``names`` on ``store``; the returned list counts the calls."""
    seen = [0]
    inside = [False]

    def wrap(real: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any) -> Any:
            if not inside[0]:
                seen[0] += 1
                if seen[0] - 1 == at:
                    inside[0] = True
                    try:
                        run()
                    finally:
                        inside[0] = False
            return real(*args)

        return call

    for name in names:
        if hasattr(store, name):
            setattr(store, name, wrap(getattr(store, name)))
    return seen


def _unhook(store: Any) -> None:
    for name in CALLS:
        store.__dict__.pop(name, None)


def _count(doors: Doors, names: tuple[str, ...], start: Callable[[_Door], Any]) -> int:
    door = doors()
    start(door)
    seen = _hook(door.store, names, -1, lambda: None)
    _load(door, "AC2")
    return seen[0]


def _load(door: _Door, label: str, held: tuple[str, ...] = ()) -> tuple[int, Any]:
    return door.load(_line(label), held=held)


def _lapse(door: _Door) -> None:
    """Whatever lease or reservation is on the row runs out: its end is written into the past."""
    read = door.store.load(ROW_KEY)
    row = json.loads(read.payload or "{}")
    if "expires_at" not in row:
        return
    row["expires_at"] = "2000-01-01T00:00:00+00:00"
    assert door.store.compare_and_set(
        ROW_KEY, read.version, read.version + 1, json.dumps(row)
    )


def _listed(door: _Door) -> tuple[str, ...] | None:
    stored = door.queue.document(f"@delivers/{LANE}")
    value = None if stored is None else json.loads(stored)
    return None if value is None else tuple(value)


def _whole(door: _Door) -> tuple[str | None, tuple[str, ...] | None, Any, bool]:
    """The stored job: the text's proves, the list, the row's state and reason, and whether it is queued."""
    text = door.queue.document(LANE)
    row = door.queue.row(LANE) or {}
    return (
        None if text is None else str(delivers_of(door.brief())),
        _listed(door),
        (row.get("state"), row.get("reason")),
        LANE in door.queue.rows(),
    )


def test_delivers_corrected_one_write_a_held_load_beside_a_stalled_load_keeps_hold_and_list(
    doors: Doors,
) -> None:
    """A load stalls before any one of its writes; its reservation, if it has one, runs out; a held load of the job
    goes through. The job stays held and has a list that is its text's."""

    def stored(door: _Door) -> None:
        assert _load(door, "AC1")[0] == 0

    for at in range(_count(doors, WRITES, stored)):
        door = doors()
        stored(door)
        answers: list[tuple[int, Any]] = []

        def meanwhile(door: _Door = door, answers: list[Any] = answers) -> None:
            _lapse(door)
            answers.append(_load(door, "AC3", HELD))

        _hook(door.store, WRITES, at, meanwhile)
        _load(door, "AC2")
        _unhook(door.store)
        ((code, _answer),) = answers
        if code != 0:
            continue
        row = door.queue.row(LANE) or {}
        assert (row.get("state"), row.get("reason")) == ("held", "wait"), (at, row)
        assert _listed(door) == delivers_of(door.brief()), (at, _whole(door))
        assert not door.queue.lease(LANE, "run-1"), at


@pytest.mark.parametrize("stored_first", [False, True], ids=["new", "stored"])
def test_delivers_corrected_one_write_a_killed_held_load_run_again_answers_what_is_stored(
    doors: Doors, stored_first: bool
) -> None:
    """A held load ends at each store call in turn. Run again, a success means the job has its text and its hold."""

    def seed(door: _Door) -> None:
        if stored_first:
            assert _load(door, "AC1")[0] == 0

    def count() -> int:
        door = doors()
        seed(door)
        seen = _hook(door.store, CALLS, -1, lambda: None)
        _load(door, "AC2", HELD)
        return seen[0]

    for at in range(count()):
        door = doors()
        seed(door)

        def stop() -> None:
            raise _Stopped

        _hook(door.store, CALLS, at, stop)
        with pytest.raises(_Stopped):
            _load(door, "AC2", HELD)
        _unhook(door.store)
        _lapse(door)
        code, answer = _load(door, "AC2", HELD)
        if code != 0:
            continue
        assert door.queue.document(LANE) is not None, (at, answer)
        row = door.queue.row(LANE) or {}
        assert (row.get("state"), row.get("reason")) == ("held", "wait"), (at, row)


PAST = "2000-01-01T00:00:00+00:00"
FUTURE = "2999-01-01T00:00:00+00:00"
LOADER = {"state": "leased", "holder": "queue-load-earlier", "expires_at": PAST}
AC1, AC2, AC3 = ("AC1",), ("AC2",), ("AC3",)
QUEUED = (None, None)
HOLD = ("held", "wait")


def _job(label: tuple[str, ...], row: tuple[Any, Any] = QUEUED) -> tuple[Any, ...]:
    """A whole stored job: the text and the list name ``label``, the row is ``row``, and it is queued."""
    return (str(label), label, row, True)


def _stored_job(doors: Doors) -> _Door:
    door = doors()
    assert _load(door, "AC1")[0] == 0
    return door


def _before_write(door: _Door, run: Callable[[], None]) -> list[int]:
    """``run`` between the load's read and its write: just before its first group write."""
    return _hook(door.store, ("compare_and_set_many",), 0, run)


def _take(door: _Door, *, finish: bool) -> None:
    assert door.queue.lease(LANE, "run-1")
    assert door.queue.mark_started(LANE, "run-1")
    if finish:
        assert door.queue.complete(LANE, "run-1")


def _give_back(door: _Door) -> None:
    assert door.queue.lease(LANE, "run-1")
    assert door.queue.release(LANE, "run-1", "gave back")


def _close(door: _Door) -> None:
    assert door.queue.retire(LANE, "operator", "closed by hand")


def _other_load(label: str, held: tuple[str, ...] = ()) -> Callable[[_Door], None]:
    def run(door: _Door) -> None:
        code, answer = _load(door, label, held)
        assert code == 0, answer
        assert answer["stored_names"] == [LANE]

    return run


# What happens while a load of AC2 over a stored AC1 job is between its read and its write; then, hand-worked, the
# job afterwards and whether the stalled load says it stored it.
MEANWHILE: dict[str, tuple[Callable[[_Door], None], Any, str]] = {
    "held-load": (_other_load("AC3", HELD), _job(AC2, HOLD), "stored"),
    "plain-load": (_other_load("AC3"), _job(AC2), "stored"),
    "claim": (
        lambda door: _take(door, finish=False),
        _job(AC1, ("leased", None)),
        "not-loaded",
    ),
    "claim-and-place": (
        lambda door: _take(door, finish=True),
        _job(AC1, ("refused", "needs-split")),
        "needs-split",
    ),
    "close": (_close, _job(AC2, ("refused", "closed by hand")), "stored"),
    "release": (_give_back, _job(AC2, ("released", "gave back")), "stored"),
}


@pytest.mark.parametrize("name", MEANWHILE)
def test_delivers_corrected_one_write_stalled_load_leaves_one_whole_job(
    name: str, doors: Doors
) -> None:
    meanwhile, expected, said = MEANWHILE[name]
    door = _stored_job(doors)
    _before_write(door, lambda: meanwhile(door))
    code, answer = _load(door, "AC2")
    _unhook(door.store)
    whole = _whole(door)
    if said == "needs-split":
        assert whole[:2] == expected[:2], whole
        assert whole[2][0] == "refused"
        assert str(whole[2][1]).startswith("needs-split: q-a claimed")
        assert answer["refused"][0]["reason"] == whole[2][1]
    else:
        assert whole == expected, whole
    assert (code == 0, answer["stored_names"] == [LANE]) == (said == "stored",) * 2
    assert answer.get("not_loaded", []) == ([LANE] if said == "not-loaded" else [])


# Hand-worked end of an undisturbed load of AC2: a held load over a queued job takes the given work and holds it.
UNDISTURBED = {
    ("new", "plain"): _job(AC2),
    ("new", "held"): _job(AC2, HOLD),
    ("stored", "plain"): _job(AC2),
    # A held load of a job nobody has leased takes the text it is given.
    ("stored", "held"): _job(AC2, HOLD),
}


@pytest.mark.parametrize(
    ("seeded", "kind"),
    UNDISTURBED,
    ids=[
        "new-plain",
        "new-held",
        "stored-plain",
        "stored-held-takes-the-given-text",
    ],
)
def test_delivers_corrected_one_write_killed_at_any_call_then_loaded_again(
    doors: Doors, seeded: str, kind: str
) -> None:
    held = HELD if kind == "held" else ()

    def start() -> _Door:
        return _stored_job(doors) if seeded == "stored" else doors()

    door = start()
    before = _whole(door)[:3]
    seen = _hook(door.store, CALLS, -1, lambda: None)
    assert _load(door, "AC2", held)[0] == 0
    _unhook(door.store)
    assert _whole(door) == UNDISTURBED[(seeded, kind)]
    for at in range(seen[0]):
        door = start()

        def stop() -> None:
            raise _Stopped

        _hook(door.store, CALLS, at, stop)
        with pytest.raises(_Stopped):
            _load(door, "AC2", held)
        _unhook(door.store)
        # Whole or not at all, already before anything is loaded again.
        assert _whole(door)[:3] in (before, UNDISTURBED[(seeded, kind)][:3]), at
        code, answer = _load(door, "AC2", held)
        assert (code, answer["stored_names"]) == (0, [LANE]), (at, answer)
        assert _whole(door) == UNDISTURBED[(seeded, kind)], (at, _whole(door))
        assert door.queue.lease(LANE, "run-1") is (kind == "plain"), at


# The state table: every state a stored job can have, times a load and a held load of it.
NOTED = "note: corrected"


def _given(change: str) -> str:
    """The line a load is given over a stored AC1 job: the same line, the same list in another text, or another list."""
    label = "AC2" if change == "list" else "AC1"
    line = _line(label)
    if change != "text":
        return line
    return line.replace(f"proves: {label}", f"proves: {label}\\n{NOTED}")


def _lease(door: _Door) -> None:
    assert door.queue.lease(LANE, "run-1")


def _start(door: _Door) -> None:
    _lease(door)
    assert door.queue.mark_started(LANE, "run-1")


def _delay(door: _Door) -> None:
    _lease(door)
    assert door.queue.release(LANE, "run-1", "later", delay_seconds=10**9)


def _lapsed(prepare: Callable[[_Door], None]) -> Callable[[_Door], None]:
    def run(door: _Door) -> None:
        prepare(door)
        _lapse(door)

    return run


def _reopened(door: _Door) -> None:
    _take(door, finish=True)
    assert door.queue.reopen(LANE, "claimed, then ended", keep_start=True)


def _left_by_a_loader(door: _Door) -> None:
    _seed(door, ROW_KEY, LOADER)


def _unlisted(door: _Door) -> None:
    read = door.store.load(LIST_KEY)
    assert door.store.compare_and_set(
        LIST_KEY, read.version, read.version + 1, json.dumps("null")
    )


# A state: how a stored AC1 job reaches it, and the word a refusal names it by.
STATES: dict[str, tuple[Callable[[_Door], None] | None, str]] = {
    "absent": (None, ""),
    "queued": (lambda _: None, "queued"),
    "unlisted": (_unlisted, "queued"),
    "held": (
        lambda door: _other_load(
            "AC1", ("--held", "--reason", "old", "--until", "2999-01-01T00:00:00Z")
        )(door),
        "held",
    ),
    "released": (_give_back, "released"),
    "delayed": (_delay, "released"),
    "left-by-a-loader": (_left_by_a_loader, "leased"),
    "leased": (_lease, "leased"),
    "lease-ended": (_lapsed(_lease), "leased"),
    "started": (_lapsed(_start), "started"),
    "reopened": (_reopened, "started"),
    "done": (lambda door: _take(door, finish=True), "done"),
    "refused": (_close, "refused"),
}
# The states a held load can leave held; a refused job is one nothing places. Any other keeps its text under a held load.
TAKES_A_HOLD = ("absent", "queued", "unlisted", "held", "released", "delayed")
TAKES_A_HOLD += ("left-by-a-loader", "refused")
# A lane has these: another list ends their line.
CLAIMED = ("started", "reopened", "done")


def _outcome(state: str, kind: str, change: str) -> str:
    if state == "leased":
        return "kept"
    if state in CLAIMED and change == "list":
        return "split"
    if kind == "held" and state not in TAKES_A_HOLD and change != "same":
        return "kept"
    return "stored"


CELLS = [
    (state, kind, change)
    for state in STATES
    for kind in ("load", "held")
    for change in ("same", "text", "list")
    # A list left unset keeps the stored work: test_delivers_corrected_one_write_unset_list_is_read_from_the_kept_work
    if not (state == "unlisted" and change != "same")
    and not (state == "absent" and change != "list")
]


@pytest.mark.parametrize(
    ("state", "kind", "change"), CELLS, ids=["-".join(cell) for cell in CELLS]
)
def test_delivers_corrected_one_write_load_truth_table(
    state: str, kind: str, change: str, doors: Doors
) -> None:
    """A job is named stored only when the text and the list stored now are the ones given."""
    prepare, word = STATES[state]
    door = doors()
    if prepare is not None:
        assert _load(door, "AC1")[0] == 0
        prepare(door)
    old_text, old_list = door.queue.document(LANE), _listed(door)
    old_row = door.queue.row(LANE)
    line = _given(change)
    code, answer = door.load(line, held=HELD if kind == "held" else ())
    text, listed, row = door.queue.document(LANE), _listed(door), door.queue.row(LANE)
    given_text, given_list = (
        line.rstrip("\n"),
        delivers_of(line.split("\t")[5].replace("\\n", "\n")),
    )
    said = LANE in answer["stored_names"]
    assert not said or (text, listed) == (given_text, given_list), (
        "named stored, not stored"
    )
    expected = _outcome(state, kind, change)
    assert (code == 0, said) == (expected == "stored",) * 2, answer
    if expected == "stored":
        if kind == "held" and state in TAKES_A_HOLD and state != "refused":
            assert (row or {}).get("state") == "held", row
            assert (row or {}).get("reason") == "wait", row
            for carried in ("not_before", "attempts") if state == "delayed" else ():
                assert (row or {})[carried] == (old_row or {})[carried], carried
            assert not door.queue.lease(LANE, "run-2")
        elif state == "left-by-a-loader":
            assert row is None
        else:
            assert row == old_row
        return
    assert (text, listed) == (old_text, old_list)
    reason = answer["refused"][0]["reason"]
    if expected == "split":
        assert reason.startswith("needs-split: q-a claimed"), reason
        assert (row or {}).get("state") == "refused", row
        return
    assert answer["not_loaded"] == [LANE]
    assert f"(state {word})" in reason, reason
    assert row == old_row


def test_delivers_corrected_one_write_load_truth_claimed_delayed_job_keeps_its_delay(
    doors: Doors, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claimed job that waits out a delay refuses another list and keeps its row, so the delay stays."""
    door = _stored_job(doors)
    _delay(door)
    claimed = fill.ModelLaneRows(frozenset(), frozenset())._replace(
        claimed=frozenset({LANE})
    )
    monkeypatch.setattr(fill, "_recent_lanes", lambda *_: claimed)
    row = door.queue.row(LANE)
    code, answer = _load(door, "AC2")
    assert code != 0, answer
    assert answer["refused"][0]["reason"].startswith("needs-split: q-a claimed")
    assert door.queue.row(LANE) == row, "the delay the job waits out is gone"
    assert _listed(door) == AC1


def _unknown_outcome(door: _Door) -> None:
    """The group write is committed and its answer is lost."""
    real = door.store.compare_and_set_many

    def write(changes: Any) -> bool:
        assert real(changes)
        raise FloorFillUnreadableError("store-unreachable:the answer was lost")

    door.store.compare_and_set_many = write


def test_delivers_corrected_one_write_unknown_outcome_is_decided_by_the_next_read(
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    _unknown_outcome(door)
    with pytest.raises(FloorFillUnreadableError):
        _load(door, "AC2")
    _unhook(door.store)
    assert _whole(door) == _job(AC2)
    assert _load(door, "AC2")[0] == 0
    assert _whole(door) == _job(AC2)

    door = _stored_job(doors)
    _unknown_outcome(door)
    with pytest.raises(FloorFillUnreadableError):
        _load(door, "AC2")
    _unhook(door.store)
    _take(door, finish=True)
    code, answer = _load(door, "AC3")
    assert code != 0, answer
    assert _whole(door)[:2] == (str(AC2), AC2)


def _seed(door: _Door, key: str, value: Any) -> None:
    read = door.store.load(key)
    assert door.store.compare_and_set(
        key, read.version, read.version + 1, json.dumps(value)
    )


OTHER_WRITES: dict[str, tuple[str, Any]] = {
    "row": (ROW_KEY, {"state": "released"}),
    "text": (TEXT_KEY, _line("AC3").rstrip("\n")),
    "list": (LIST_KEY, '["AC3"]'),
    "age": (AGE_KEY, "2020-01-01T00:00:00Z"),
}


@pytest.mark.parametrize("present", [False, True], ids=["absent", "present"])
@pytest.mark.parametrize("which", OTHER_WRITES)
def test_delivers_corrected_one_write_any_row_written_meanwhile_is_read_again(
    doors: Doors, which: str, present: bool
) -> None:
    """Another writer inserts or changes one of the four rows between read and write: nothing lands over it unread."""
    door = _stored_job(doors) if present else doors()
    key, value = OTHER_WRITES[which]
    groups: list[bool] = []
    real = door.store.compare_and_set_many

    def write(changes: Any) -> bool:
        if not groups:
            if which == "text" and not present:
                assert door.queue.insert_documents({LANE: value}) == (LANE,)
            elif which == "text":
                door.queue.put_document(LANE, value)
            else:
                _seed(door, key, value)
        groups.append(real(changes))
        return groups[-1]

    door.store.compare_and_set_many = write
    code, answer = _load(door, "AC2")
    _unhook(door.store)
    assert code == 0, answer
    assert groups == [False, True]
    assert _whole(door)[:2] == (str(AC2), AC2)


def test_delivers_corrected_one_write_gives_up_after_the_queue_attempts(
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    tried: list[int] = []

    def write(changes: Any) -> bool:
        tried.append(1)
        return False

    door.store.compare_and_set_many = write
    code, answer = _load(door, "AC2")
    assert code != 0, answer
    assert answer["not_loaded"] == [LANE]
    assert answer["stored_names"] == []
    assert len(tried) == len(door.queue.attempts())


def _rows(door: _Door, row: Any, *, text: str | None, listed: str | None) -> None:
    """Seed the job's rows directly, as an earlier version left them."""
    for key, value in ((ROW_KEY, row), (TEXT_KEY, text), (LIST_KEY, listed)):
        if value is not None:
            _seed(door, key, value)


@pytest.mark.parametrize(
    "row",
    [
        None,
        LOADER,
        {"state": "released", "reason": "gave back"},
        {"state": "held", "reason": "old", "held_until": FUTURE},
    ],
    ids=["no-row", "ended-loader", "released", "held"],
)
@pytest.mark.parametrize("held", [(), HELD], ids=["plain", "held"])
def test_delivers_corrected_one_write_missing_work_is_stored_whole(
    doors: Doors, row: Any, held: tuple[str, ...]
) -> None:
    door = doors()
    _rows(door, row, text=None, listed="null")
    code, answer = _load(door, "AC2", held)
    assert (code, answer["stored_names"]) == (0, [LANE]), answer
    text, listed, state, queued = _whole(door)
    assert (text, listed, queued) == (str(AC2), AC2, True)
    assert door.queue.document(f"@loaded-at/{LANE}")
    if held:
        assert state == HOLD


@pytest.mark.parametrize(
    "row",
    [
        {"state": "done", "holder": "run-1"},
        {"state": "refused", "reason": "r"},
        {"state": "leased", "holder": "run-1", "expires_at": FUTURE},
        {**LOADER, "started_at": PAST},
    ],
    ids=["done", "refused", "live-lease", "started"],
)
def test_delivers_corrected_one_write_missing_work_of_a_closed_or_taken_job(
    doors: Doors, row: Any
) -> None:
    door = doors()
    _rows(door, row, text=None, listed=None)
    code, answer = _load(door, "AC2")
    assert code != 0, answer
    assert (answer["not_loaded"], answer["stored"]) == ([LANE], 0)
    assert door.queue.document(LANE) is None
    assert door.queue.row(LANE) == row


@pytest.mark.parametrize("row", [None, LOADER], ids=["list-unset", "and-ended-loader"])
@pytest.mark.parametrize("held", [(), HELD], ids=["plain", "held"])
def test_delivers_corrected_one_write_unset_list_is_read_from_the_kept_work(
    doors: Doors, row: Any, held: tuple[str, ...]
) -> None:
    door = doors()
    work = _line("AC1").rstrip("\n")
    _rows(door, row, text=work, listed="null")
    code, answer = _load(door, "AC2", held)
    assert (code, answer["stored_names"]) == (0, [LANE]), answer
    assert door.queue.document(LANE) == work
    assert _listed(door) == AC1
    assert (door.queue.row(LANE) or {}).get("state") == ("held" if held else None)


@pytest.mark.parametrize("held", [(), HELD], ids=["plain", "held"])
def test_delivers_corrected_one_write_ended_loader_reservation_counts_as_no_lease(
    doors: Doors, held: tuple[str, ...]
) -> None:
    door = doors()
    _rows(door, LOADER, text=_line("AC1").rstrip("\n"), listed='["AC1"]')
    assert _load(door, "AC1", held)[0] == 0
    assert (door.queue.row(LANE) or {}).get("state") == ("held" if held else None)
    assert door.queue.lease(LANE, "run-1") is not bool(held)


@pytest.mark.parametrize(
    "row",
    [
        {"state": "leased", "holder": "run-1", "expires_at": PAST},
        {**LOADER, "started_at": PAST},
    ],
    ids=["another", "a-started-loader-row"],
)
def test_delivers_corrected_one_write_ended_lease_of_another_keeps_its_row(
    doors: Doors, row: dict[str, Any]
) -> None:
    door = doors()
    _rows(door, row, text=_line("AC1").rstrip("\n"), listed='["AC1"]')
    assert _load(door, "AC1", HELD)[0] == 0
    assert door.queue.row(LANE) == row


@pytest.mark.parametrize("held", [(), HELD], ids=["plain", "held"])
def test_delivers_corrected_one_write_ended_loader_over_a_refused_job_stays_refused(
    doors: Doors, held: tuple[str, ...]
) -> None:
    door = doors()
    row = {**LOADER, "state": "refused", "reason": "r"}
    _rows(door, row, text=_line("AC1").rstrip("\n"), listed='["AC1"]')
    assert _load(door, "AC1", held)[0] == 0
    assert door.queue.row(LANE) == row


@pytest.mark.parametrize("held", [(), HELD], ids=["plain", "held"])
def test_delivers_corrected_one_write_recovery_keeps_a_delay_the_job_waits_out(
    doors: Doors, held: tuple[str, ...]
) -> None:
    door = doors()
    row = {**LOADER, "not_before": FUTURE, "attempts": 2, "reason": "delayed"}
    _rows(door, row, text=_line("AC1").rstrip("\n"), listed='["AC1"]')
    assert _load(door, "AC1", held)[0] == 0
    stored = door.queue.row(LANE) or {}
    assert (stored["not_before"], stored["attempts"]) == (FUTURE, 2)
    assert stored["state"] == ("held" if held else "released")
    assert not door.queue.lease(LANE, "run-1")


HISTORY = {"attempts": 2, "restarts": 1, "host_state_ends": 3}


@pytest.mark.parametrize(
    "claimed",
    [
        {"state": "done", "holder": "run-1", "started_at": PAST, **HISTORY},
        {
            "state": "leased",
            "holder": "run-1",
            "expires_at": PAST,
            "started_at": PAST,
            **HISTORY,
        },
    ],
    ids=["placed", "lease-ended"],
)
def test_delivers_corrected_one_write_refusal_row_is_the_one_of_three_writes(
    doors: Doors, claimed: dict[str, Any]
) -> None:
    """One write leaves what reopen, lease and refuse left, field by field."""
    door, other = _stored_job(doors), _stored_job(doors)
    for each in (door, other):
        _seed(each, ROW_KEY, claimed)
    assert _load(door, "AC2")[0] != 0
    row = dict(door.queue.row(LANE) or {})
    reason = row["reason"]
    other.queue.reopen(LANE, "needs-split", counted=False, keep_start=True)
    assert other.queue.lease(LANE, row["holder"])
    assert other.queue.refuse(LANE, row["holder"], reason)
    assert row == other.queue.row(LANE)


def test_delivers_corrected_one_write_refusal_is_stored_before_the_ledger_row(
    doors: Doors, monkeypatch: pytest.MonkeyPatch
) -> None:
    door = _stored_job(doors)
    _take(door, finish=True)
    at_append: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        fill,
        "ended_appender",
        lambda *_: lambda *_row: at_append.append(_whole(door)),
    )
    code, answer = _load(door, "AC2")
    ((_, listed, (state, reason), _),) = at_append
    assert (listed, state) == (AC1, "refused")
    again, replay = _load(door, "AC2")
    assert (again, replay["refused"]) == (code, answer["refused"])
    assert answer["refused"][0]["reason"] == reason


def test_delivers_corrected_one_write_two_loads_of_two_jobs_in_opposite_order_end(
    doors: Doors,
) -> None:
    door = doors()
    first = _line("AC1")
    second = first.replace("q-a\t", "q-b\t")
    sources = [door.root / name for name in ("one.tsv", "two.tsv")]
    sources[0].write_text(first + second, encoding="utf-8")
    sources[1].write_text(second + first, encoding="utf-8")
    together = threading.Barrier(2, timeout=30)
    codes: list[int] = []

    def run(source: Path) -> None:
        together.wait()
        codes.append(door.load_file(source))

    door.load_file = lambda source: _run_load(door, source)
    threads = [threading.Thread(target=run, args=(s,), daemon=True) for s in sources]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not any(thread.is_alive() for thread in threads)
    assert codes == [0, 0]
    assert sorted(door.queue.pending()) == ["q-a", "q-b"]


def _run_load(door: _Door, source: Path) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for name in fill.VERBS:
        fill.add_arguments(sub.add_parser(name), name)
    argv = ["queue-load", "--file", str(source), "--registry-root", str(door.root)]
    env = {"ONEX_PR_WATCHER_STATE": str(door.state)}
    return fill.run_verb(parser.parse_args(argv), store=door.store, environ=env)


def _change(key: str, expected: int, payload: str) -> ModelStateChange:
    return ModelStateChange(
        key=key, expected_version=expected, new_version=expected + 1, payload=payload
    )


@pytest.fixture(params=["memory", "sqlite"])
def group_store(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    if request.param == "sqlite":
        return SqliteFloorStateStore(str(tmp_path / "rows.db"), busy_timeout_seconds=10)
    return InMemoryFloorStateStore()


def test_delivers_corrected_one_write_group_with_one_stale_row_writes_nothing(
    group_store: Any,
) -> None:
    for key in ("a", "b", "c"):
        assert group_store.compare_and_set(key, 0, 1, '{"v": 1}')
    stale = (
        _change("a", 1, '{"v": 2}'),
        _change("b", 1, '{"v": 2}'),
        _change("c", 7, '{"v": 2}'),
    )
    assert group_store.compare_and_set_many(stale) is False
    for key in ("a", "b", "c"):
        read = group_store.load(key)
        assert (json.loads(read.payload), read.version) == ({"v": 1}, 1), key
    fresh = (_change("a", 1, '{"v": 2}'), _change("new", 0, '{"v": 2}'))
    assert group_store.compare_and_set_many(fresh) is True
    assert [group_store.load(k).version for k in ("a", "new")] == [2, 1]
    present = (_change("b", 1, '{"v": 2}'), _change("new", 0, '{"v": 3}'))
    assert group_store.compare_and_set_many(present) is False
    assert group_store.load("b").version == 1


def test_delivers_corrected_one_write_two_group_writers_one_wins(
    group_store: Any,
) -> None:
    """Each writes a row of its own and the two shared rows, handed over in opposite orders."""
    for key in ("a-one", "a-two", "z-1", "z-2"):
        assert group_store.compare_and_set(key, 0, 1, '{"v": 1}')
    _race_writers(group_store, group_store)


def _race_writers(first: Any, second: Any) -> None:
    writes = (
        ("z-2", "z-1", "a-one"),
        ("z-1", "z-2", "a-two"),
    )
    together = threading.Barrier(2, timeout=10)
    won: list[bool | None] = [None, None]

    def go(index: int, store: Any) -> None:
        together.wait()
        won[index] = store.compare_and_set_many(
            tuple(_change(key, 1, f'{{"v": {index}}}') for key in writes[index])
        )

    threads = [
        threading.Thread(target=go, args=(index, store), daemon=True)
        for index, store in enumerate((first, second))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert not any(thread.is_alive() for thread in threads)
    assert sorted(won, key=bool) == [False, True], won
    loser = won.index(False)
    own = first.load(writes[loser][2])
    assert (json.loads(own.payload), own.version) == ({"v": 1}, 1)
    for key in ("z-1", "z-2"):
        assert first.load(key).version == 2


def _activate(door: _Door, *lanes: str) -> int:
    """``queue-activate`` of the named lines; answers how many it changed."""
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for name in fill.VERBS:
        fill.add_arguments(sub.add_parser(name), name)
    argv = ["queue-activate", "--registry-root", str(door.root)]
    for lane in lanes:
        argv += ["--lane", lane]
    env = {"ONEX_PR_WATCHER_STATE": str(door.state)}
    assert fill.run_verb(parser.parse_args(argv), store=door.store, environ=env) == 0
    return int(json.loads(door.capsys.readouterr().out)["activated"])


DELAY_END = "2999-06-01T00:00:00+00:00"
TRIES = ("attempts", "restarts", "host_state_ends")


def _facts(door: _Door) -> tuple[Any, ...]:
    """The row as a job's state, the delay it waits out and its three counts of tries."""
    row = door.queue.row(LANE) or {}
    return (
        row.get("state"),
        row.get("not_before"),
        *(row.get(key, 0) for key in TRIES),
    )


def _released_row(**facts: Any) -> Callable[[_Door], None]:
    return lambda door: _seed(door, ROW_KEY, {"state": "released", **facts})


def test_delivers_corrected_one_write_hold_over_a_released_job_keeps_delay_and_tries(
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    _delay(door)
    before = _facts(door)
    assert (before[1] is not None, before[2]) == (True, 1), before
    assert _load(door, "AC1", HELD)[0] == 0
    assert _facts(door) == ("held", *before[1:])
    assert _activate(door, LANE) == 1
    assert _facts(door) == before, "activation lost the delay or the count of tries"
    assert not door.queue.lease(LANE, "run-2"), "the delayed job was leased at once"


def _none(_door: _Door) -> None:
    return None


# A stored AC1 job in one state; then, hand-worked, its row after a held load and after queue-activate of it.
# A row is (state, delay end, attempts, restarts, host_state_ends); SAME is the row as it stood before the load.
NOTHING = (None, None, 0, 0, 0)
HELD_NEW = ("held", None, 0, 0, 0)
BACK_NEW = ("released", None, 0, 0, 0)
SAME = "same"
KEEPS_WORK = object()
HOLD_CELLS: dict[str, tuple[Callable[[_Door], None], Any, Any]] = {
    "queued": (_none, HELD_NEW, BACK_NEW),
    "unlisted": (_unlisted, HELD_NEW, BACK_NEW),
    "held": (
        lambda door: _other_load(
            "AC1", ("--held", "--reason", "old", "--until", "2999-01-01T00:00:00Z")
        )(door),
        HELD_NEW,
        BACK_NEW,
    ),
    "released": (
        _give_back,
        ("held", SAME, 1, 0, 0),
        ("released", SAME, 1, 0, 0),
    ),
    "delayed": (
        _released_row(not_before=DELAY_END, attempts=3, reason="later"),
        ("held", DELAY_END, 3, 0, 0),
        ("released", DELAY_END, 3, 0, 0),
    ),
    "delay-never-tried": (
        _released_row(not_before=DELAY_END),
        ("held", DELAY_END, 0, 0, 0),
        ("released", DELAY_END, 0, 0, 0),
    ),
    "every-count": (
        _released_row(attempts=2, restarts=1, host_state_ends=4),
        ("held", None, 2, 1, 4),
        ("released", None, 2, 1, 4),
    ),
    "left-by-a-loader": (_left_by_a_loader, HELD_NEW, BACK_NEW),
    "left-by-a-loader-delayed": (
        lambda door: _seed(
            door, ROW_KEY, {**LOADER, "not_before": DELAY_END, "attempts": 2}
        ),
        ("held", DELAY_END, 2, 0, 0),
        ("released", DELAY_END, 2, 0, 0),
    ),
    "leased": (_lease, KEEPS_WORK, ("leased", None, 0, 0, 0)),
    "lease-ended": (_lapsed(_lease), ("leased", None, 0, 0, 0), SAME),
    "started": (_lapsed(_start), ("leased", None, 0, 0, 0), SAME),
    "reopened": (_reopened, ("released", None, 0, 1, 0), SAME),
    "done": (
        lambda door: _take(door, finish=True),
        ("done", None, 0, 0, 0),
        SAME,
    ),
    # queue-activate has always taken a named refused line back, with its counts when its work is unchanged.
    "refused": (_close, ("refused", None, 0, 0, 0), BACK_NEW),
}
# The states queue-activate changes after a held load.
ACTIVATES = (
    "queued",
    "unlisted",
    "held",
    "released",
    "delayed",
    "delay-never-tried",
    "every-count",
    "left-by-a-loader",
    "left-by-a-loader-delayed",
    "refused",
)


def _filled(expected: Any, before: tuple[Any, ...]) -> tuple[Any, ...]:
    if expected == SAME:
        return before
    return tuple(
        before[index] if cell == SAME else cell for index, cell in enumerate(expected)
    )


@pytest.mark.parametrize("holds", [1, 2], ids=["held-once", "held-twice"])
@pytest.mark.parametrize("state", HOLD_CELLS)
def test_delivers_corrected_one_write_hold_then_activate_table(
    state: str, holds: int, doors: Doors
) -> None:
    prepare, held, activated = HOLD_CELLS[state]
    door = _stored_job(doors)
    prepare(door)
    before = _facts(door)
    text, listed = door.queue.document(LANE), _listed(door)
    for _ in range(holds):
        code, answer = _load(door, "AC1", HELD)
        assert (code == 0) is (held is not KEEPS_WORK), answer
    kept = before if held is KEEPS_WORK else _filled(held, before)
    assert _facts(door) == kept, "after the hold"
    assert (door.queue.document(LANE), _listed(door)) == (text, listed or AC1)
    assert _activate(door, LANE) == (1 if state in ACTIVATES else 0)
    after = _filled(activated, before)
    assert _facts(door) == after, "after queue-activate"
    assert _activate(door, LANE) == 0, "a second activation changed the job"
    assert _facts(door) == after, "after the second queue-activate"
    assert (door.queue.document(LANE), _listed(door)) == (text, listed or AC1)


@pytest.mark.parametrize("state", ["released", "delayed", "every-count"])
def test_delivers_corrected_one_write_hold_with_other_work_keeps_history_and_cycles(
    state: str, doors: Doors
) -> None:
    """The hold takes another text and list; the history is the job's, through two rounds of hold and activate."""
    door = _stored_job(doors)
    HOLD_CELLS[state][0](door)
    before = _facts(door)
    for label in ("AC2", "AC3"):
        assert _load(door, label, HELD)[0] == 0
        assert _facts(door) == ("held", *before[1:])
        assert _activate(door) == 1, "activation of every held line"
        assert _facts(door) == before
        assert _listed(door) == (label,) == delivers_of(door.brief())


def test_delivers_corrected_one_write_hold_that_ran_out_is_still_given_back_whole(
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    HOLD_CELLS["delayed"][0](door)
    before = _facts(door)
    assert _load(door, "AC1", HELD)[0] == 0
    read = door.store.load(ROW_KEY)
    row = {**json.loads(read.payload or "{}"), "held_until": PAST}
    assert door.store.compare_and_set(
        ROW_KEY, read.version, read.version + 1, json.dumps(row)
    )
    assert not door.queue.lease(LANE, "run-2"), "the ran-out hold ended the delay"
    assert _activate(door, LANE) == 1
    assert _facts(door) == before


ENDED_LEASE = {"state": "leased", "holder": "run-1", "expires_at": PAST}
AGAIN = "; load it again later"
WITHOUT_HELD = "; to replace its work, load it without --held"


def test_delivers_corrected_one_write_held_load_stores_missing_work_over_an_ended_lease(
    doors: Doors,
) -> None:
    """Work that is missing is stored as new, so a held load holds it, whatever unclaimed row is left."""
    door = doors()
    _rows(door, ENDED_LEASE, text=None, listed=None)
    code, answer = _load(door, "AC2", HELD)
    assert (code, answer["stored_names"]) == (0, [LANE]), answer
    assert _whole(door) == _job(AC2, HOLD)


def test_delivers_corrected_one_write_held_load_compares_the_stored_list_too(
    doors: Doors,
) -> None:
    """The stored text is the given one and the stored list is not: that is other work, and this job cannot be held."""
    door = doors()
    _rows(door, ENDED_LEASE, text=_line("AC2").rstrip("\n"), listed='["AC1"]')
    code, answer = _load(door, "AC2", HELD)
    assert (code != 0, answer["not_loaded"]) == (True, [LANE]), (
        "a held load named a job stored that it did not hold"
    )
    assert (_listed(door), door.queue.row(LANE)) == (AC1, ENDED_LEASE)


@pytest.mark.parametrize(
    ("state", "word"), [("done", "done"), ("live-lease", "leased")]
)
def test_delivers_corrected_one_write_missing_work_refusal_names_the_state(
    state: str, word: str, doors: Doors
) -> None:
    row = (
        {"state": "done", "holder": "run-1"}
        if state == "done"
        else {"state": "leased", "holder": "run-1", "expires_at": FUTURE}
    )
    door = doors()
    _rows(door, row, text=None, listed=None)
    _code, answer = _load(door, "AC2")
    reason = answer["refused"][0]["reason"]
    assert f"(state {word})" in reason, reason


def test_delivers_corrected_one_write_claimed_meanwhile_refusal_names_the_state(
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    _before_write(door, lambda: _take(door, finish=True))
    _code, answer = _load(door, "AC1")
    _unhook(door.store)
    reason = answer["refused"][0]["reason"]
    assert "was claimed while this load ran (state done)" in reason, reason


@pytest.mark.parametrize(
    ("prepare", "held", "fix"),
    [(_lapsed(_lease), HELD, WITHOUT_HELD), (_lease, (), AGAIN)],
    ids=["cannot-be-held", "held-by-another"],
)
def test_delivers_corrected_one_write_not_loaded_names_what_to_do(
    prepare: Callable[[_Door], None],
    held: tuple[str, ...],
    fix: str,
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    prepare(door)
    _code, answer = _load(door, "AC2", held)
    reason = answer["refused"][0]["reason"]
    assert reason.endswith(fix), reason


def test_delivers_corrected_one_write_activation_leaves_nothing_of_the_hold(
    doors: Doors,
) -> None:
    door = _stored_job(doors)
    _released_row(attempts=1, reason="gave back")(door)
    assert _load(door, "AC1", HELD)[0] == 0
    assert _activate(door, LANE) == 1
    assert door.queue.row(LANE) == {"state": "released", "attempts": 1}


def test_delivers_corrected_one_write_refused_job_with_new_work_still_starts_fresh(
    doors: Doors,
) -> None:
    """A refused row is not a held one: activation keeps its counts only for unchanged work."""
    door = _stored_job(doors)
    _give_back(door)
    _close(door)
    assert _load(door, "AC2", HELD)[0] == 0
    assert (door.queue.row(LANE) or {}).get("state") == "refused"
    assert _activate(door, LANE) == 1
    assert door.queue.row(LANE) == {"state": "released"}


def test_delivers_corrected_one_write_a_fenced_step_keeps_both_rules() -> None:
    """A Temporal step's store writes a load's group, and an older attempt's group writes nothing."""
    store = InMemoryFloorStateStore()

    def step(attempt: int) -> HandlerFloorFillWorkQueue:
        admitted = HandlerQueueStepAdmission().handle(
            ModelQueueStepAdmissionRequest(
                verb="queue-plan",
                env={
                    "ONEX_RUN_STEP_KEY": "run/plan",
                    "ONEX_RUN_STEP_ATTEMPT": str(attempt),
                    "PATH": "/usr/bin:/bin",
                },
                config={
                    "second_filler": {"job": "fill-tick", "read_argv": ["true"]},
                    "lane_rows": {"timeout_seconds": 30},
                },
                store=store,
            )
        )
        return HandlerFloorFillWorkQueue(
            store=admitted.store,
            now=lambda: datetime(2026, 12, 30, tzinfo=UTC),
            lease_ttl_seconds=600,
        )

    def load(queue: HandlerFloorFillWorkQueue, text: str) -> bool:
        job = queue.read_job("a", "list-a", "at-a")
        return queue.load_job("a", job, text, "[]", "2026-12-30T00:00:00Z", None)

    older, newer = step(1), step(2)
    assert load(older, "first")
    assert load(newer, "second")
    assert not load(older, "third")
    assert older.document("a") == "second"
