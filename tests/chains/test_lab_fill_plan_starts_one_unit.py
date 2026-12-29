# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A decided lab-fill plan sends one unit command, once, or records why not (OMN-28431).

Cases whose right answer is written down before the run: the item of ``_ITEM`` with
``_UNIT`` must send one command to host h1; the same item without ``_UNIT`` must be
recorded as refused. An input the test cannot read makes the case "not judged".
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)

from omnimarket.models.model_lab_fill_fire_headroom import ModelLabFillDecidedRecord
from omnimarket.models.model_lab_fill_work_unit import (
    ModelLabFillUnitState,
)
from omnimarket.nodes.node_lab_fill_orchestrator.handlers.handler_lab_fill_fire_headroom import (
    HandlerLabFillFireHeadroom,
)
from omnimarket.nodes.node_lab_fill_orchestrator.handlers.handler_lab_fill_unit_start import (
    HandlerLabFillUnitStart,
)
from omnimarket.nodes.node_lab_fill_unit_reducer.handlers.handler_lab_fill_unit_reducer import (
    HandlerLabFillUnitReducer,
    ModelLabFillUnitEvent,
    next_row,
)
from omnimarket.nodes.node_lab_fill_unit_reducer.state_codec import (
    ModelLabFillUnitRow,
    StateIoCodec,
    stage_row,
)
from omnimarket.nodes.node_lab_fill_waiting_effect.handlers import (
    handler_lab_fill_waiting_units as waiting,
)
from omnimarket.nodes.node_lab_fill_waiting_effect.handlers.handler_lab_fill_waiting_units import (
    HandlerLabFillWaitingUnits,
)
from omnimarket.nodes.node_lab_fill_waiting_effect.handlers.waiting_unit_reader import (
    PostgresWaitingUnitReader,
)
from omnimarket.nodes.node_lab_fill_waiting_effect.models import (
    ModelLabFillUnitCheckDue,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitTaken,
)

# A limit for these cases only; the running value is read from the settings store.
_LIMIT = 300
# The second at which every row of these cases is inserted.
_ROW_AT = 100
_NODES = Path(__file__).parents[2] / "src" / "omnimarket" / "nodes"
_SHA = "1" * 40
_ITEM: dict[str, object] = {
    "lane": "lab-fill-omn1-0101",
    "ticket": "OMN-1",
    "host": "h1",
}
_UNIT: dict[str, object] = {
    "repo": "owner/name",
    "commit_sha": _SHA,
    "argv": ["uv", "run", "pytest", "-q"],
    "timeout_seconds": 600,
    "kind": "test",
}


def _need(source: Mapping[str, object], name: str) -> object:
    """An input of a case. A missing one stops the case: not judged, never refused."""
    if name not in source:
        pytest.fail(f"NOT JUDGED: missing input {name!r}")
    return source[name]


def _contract(node: str) -> dict[str, object]:
    data: dict[str, object] = yaml.safe_load(
        (_NODES / node / "contract.yaml").read_text(encoding="utf-8")
    )
    return data


def _topic(name: str) -> object:
    seam = _need(_contract("node_lab_fill_orchestrator"), "lab_work_seam")
    assert isinstance(seam, dict)
    return _need(seam, name)


def _plan(*items: object) -> ModelLabFillDecidedRecord:
    return ModelLabFillDecidedRecord.model_validate({"dispatch": list(items)})


def test_a_missing_input_is_not_judged_and_named() -> None:
    planted = {key: value for key, value in _UNIT.items() if key != "commit_sha"}
    with pytest.raises(pytest.fail.Exception, match=r"NOT JUDGED.*commit_sha"):
        _need(planted, "commit_sha")


def _planned(item: object) -> object:
    """The planned-unit event a fresh orchestrator process emits for one item."""
    events = HandlerLabFillFireHeadroom().handle(_plan(item)).events
    assert [e.event_type for e in events] == [_topic("planned_topic")]
    return events[0].payload


class _Table:
    """The runtime's side of state_io: versioned rows and a compare-and-set write."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, int]] = {}
        #: Each row's insert time, the table's ``created_at`` column.
        self.created: dict[str, datetime] = {}

    def waiting(self, created_by: datetime) -> tuple[str, ...]:
        """The reader's answer: rows in state ``sent`` that stood at ``created_by``."""
        return tuple(
            key
            for key, (payload, _) in sorted(self.rows.items())
            if StateIoCodec().decode(payload).state == "sent"
            and self.created[key] <= created_by
        )

    def run(self, event: ModelLabFillUnitEvent) -> tuple[int, object]:
        """One dispatch: the version it read, and what the handler returned."""
        key = event.plan_unit_key
        stored = self.rows.get(key)
        payload, version = stored if stored else (None, -1)
        bound = CONTEXTVAR_STATE_IO_ROWS.set({key: (payload, version)})
        try:
            return version, HandlerLabFillUnitReducer().handle(event)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(bound)

    def write(self, key: str, read_version: int) -> bool:
        """Persist what the dispatch staged; False when another write won."""
        staged = StateIoCodec().flush(key)
        current = self.rows.get(key)
        if staged is None or (current[1] if current else -1) != read_version:
            return False
        self.rows[key] = (staged, read_version + 1)
        self.created.setdefault(key, datetime.fromtimestamp(_ROW_AT, tz=UTC))
        return True


def _event(planned: object) -> ModelLabFillUnitEvent:
    return ModelLabFillUnitEvent.model_validate(planned.model_dump(mode="json"))


def _start(table: _Table, planned: object) -> list[str]:
    """What one plan delivery ends up sending, by class name."""
    event = _event(planned)
    version, state = table.run(event)
    if state is None or not table.write(event.plan_unit_key, version):
        return []
    sent = HandlerLabFillUnitStart().handle(state).events
    return [type(e.payload).__name__ for e in sent]


def test_a_plan_has_one_start_after_restart() -> None:
    item = {**_ITEM, "workUnit": _UNIT}
    table = _Table()

    sent = ["ModelLabFillUnitDispatched", "ModelLabWorkUnitRequest"]
    assert _start(table, _planned(item)) == sent
    assert _start(table, _planned(item)) == []
    payload, version = table.rows[_planned(item).work_unit_id]
    row = StateIoCodec().decode(payload)
    assert (row.state, version) == ("sent", 0)
    assert (row.host, row.revision, row.ticket) == ("h1", _SHA, "OMN-1")


def test_two_copies_that_read_no_row_make_one_start_after_restart() -> None:
    table = _Table()
    event = _event(_planned({**_ITEM, "workUnit": _UNIT}))
    key = event.plan_unit_key
    first_version, first = table.run(event)
    first_staged = StateIoCodec().flush(key)
    second_version, second = table.run(event)
    second_staged = StateIoCodec().flush(key)
    assert first is not None
    assert second is not None

    won = []
    for staged, version in (
        (first_staged, first_version),
        (second_staged, second_version),
    ):
        stage_row(StateIoCodec().decode(staged or ""))
        won.append(table.write(key, version))

    assert won == [True, False]
    assert table.run(event)[1] is None


def test_a_plan_delivered_twice_is_planned_once() -> None:
    handler = HandlerLabFillFireHeadroom()
    plan = _plan({**_ITEM, "workUnit": _UNIT})
    first = handler.handle(plan).events

    assert [e.event_type for e in first] == [_topic("planned_topic")]
    command = first[0].payload.command
    assert command.target_host == _need(_ITEM, "host")
    assert command.commit_sha == _need(_UNIT, "commit_sha")
    assert handler.handle(plan).events == ()


@pytest.mark.parametrize(
    ("item", "reason"),
    [
        pytest.param(_ITEM, "names no work unit", id="no_work"),
        pytest.param("lab-fill-omn1-0101", "not a record", id="not_a_record"),
        pytest.param(
            {**_ITEM, "workUnit": {**_UNIT, "timeout_seconds": 0}},
            "work unit is invalid: timeout_seconds",
            id="bad_work_unit",
        ),
        pytest.param(
            {**_ITEM, "host": "", "workUnit": _UNIT},
            "names no host",
            id="no_host",
        ),
        pytest.param(
            {**_ITEM, "lane": None, "workUnit": _UNIT},
            "names no lane",
            id="no_lane",
        ),
        pytest.param(
            {**_ITEM, "workUnit": {**_UNIT, "commit_sha": "main"}},
            "unit command is invalid: commit_sha",
            id="bad_command",
        ),
    ],
)
def test_an_item_that_is_refused_is_recorded(item: object, reason: str) -> None:
    handler = HandlerLabFillFireHeadroom()
    events = handler.handle(_plan(item)).events

    assert events, "the planned item was skipped without a record"
    assert [e.event_type for e in events] == [_topic("refused_topic")]
    assert reason in events[0].payload.refused_reason
    assert handler.handle(_plan(item)).events == ()


def test_the_others_are_sent_when_one_item_is_refused_is_recorded() -> None:
    other = {**_ITEM, "lane": "lab-fill-omn2-0101", "workUnit": _UNIT}
    events = HandlerLabFillFireHeadroom().handle(_plan(_ITEM, other)).events

    assert [e.event_type for e in events] == [
        _topic("refused_topic"),
        _topic("planned_topic"),
    ]


def test_a_sent_unit_is_not_shown_as_started_and_its_end_is_stored() -> None:
    sent = next_row(None, _event(_planned({**_ITEM, "workUnit": _UNIT})))
    assert sent is not None
    assert sent.state == "sent"

    def ended(row: object, **fields: object) -> str | None:
        event = ModelLabFillUnitEvent.model_validate({**_identity(sent), **fields})
        new_row = next_row(row, event)
        return None if new_row is None else new_row.state

    assert ended(sent, status="completed", exit_code=0) == "finished"
    assert ended(sent, status="completed", exit_code=1) == "failed"
    assert ended(sent, status="timed_out") == "failed"
    assert ended(sent, status="infra_error") == "failed"
    assert ended(sent, status="refused") == "refused"
    assert ended(sent, error_message="boom") == "failed"
    assert ended(None, status="completed", exit_code=0) is None
    done = sent.model_copy(update={"state": "finished"})
    assert ended(done, status="completed", exit_code=1) is None
    refusal = ModelLabFillUnitEvent.model_validate(
        {"work_unit_id": "lf-12345678", "refused_reason": "names no work unit"}
    )
    row = next_row(None, refusal)
    assert row is not None
    assert row.state == "refused"


def _tick(seconds: int) -> ModelRuntimeTick:
    at = datetime.fromtimestamp(seconds, tz=UTC)
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="test",
        tick_interval_ms=1000,
    )


def _fold(table: _Table, payload: object) -> ModelLabFillUnitState | None:
    """One message into the reducer; whatever it staged is written, as the runtime does."""
    event = _event(payload)
    version, state = table.run(event)
    table.write(event.plan_unit_key, version)
    assert state is None or isinstance(state, ModelLabFillUnitState)
    return state


def _reader(
    table: _Table, monkeypatch: pytest.MonkeyPatch, limit: int | None = _LIMIT
) -> HandlerLabFillWaitingUnits:
    """A reader of a new process over the stored rows. It is given no state event."""
    if limit is not None:
        monkeypatch.setattr(waiting, "load_not_taken_limit", lambda: limit)
    monkeypatch.setattr(waiting, "_READER", table)
    return HandlerLabFillWaitingUnits()


def _check_due_topic() -> str:
    bus = _contract("node_lab_fill_waiting_effect")["event_bus"]
    assert isinstance(bus, dict)
    topics = _need(bus, "publish_topics")
    assert isinstance(topics, list)
    return str(topics[0])


def _sent_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Table, HandlerLabFillWaitingUnits, str]:
    """A unit whose command went out, and a reader that never heard of it."""
    table = _Table()
    state = _fold(table, _planned({**_ITEM, "workUnit": _UNIT}))
    assert state is not None
    assert HandlerLabFillUnitStart().handle(state).events
    return table, _reader(table, monkeypatch), state.work_unit_id


def _ticked(
    table: _Table, reader: HandlerLabFillWaitingUnits, seconds: int
) -> list[str]:
    """One tick through the reader and the reducer: the states the reducer said."""
    said: list[str] = []
    for check in reader.handle(_tick(seconds)).events:
        assert isinstance(check, ModelLabFillUnitCheckDue)
        state = _fold(table, check)
        if state is not None:
            said.append(state.state)
            assert HandlerLabFillUnitStart().handle(state).events == ()
    return said


def _stored(table: _Table, key: str) -> str:
    return StateIoCodec().decode(table.rows[key][0]).state


def _taken(key: str) -> ModelLabWorkUnitTaken:
    return ModelLabWorkUnitTaken(work_unit_id=key, taken_by="h1")


def _identity(row: ModelLabFillUnitRow) -> dict[str, object]:
    """The producer's receipt for the row's own request (OMN-28560)."""
    return ModelLabWorkUnitReceipt(
        work_unit_id=row.plan_unit_key,
        lane=row.lane,
        repo=row.repo,
        commit_sha=row.revision,
        target_host=row.host,
        host=row.host,
        request_digest=row.request_digest,
        status=EnumLabWorkUnitStatus.COMPLETED,
    ).model_dump(mode="json")


def _receipt(table: _Table, key: str) -> ModelLabFillUnitEvent:
    row = StateIoCodec().decode(table.rows[key][0])
    return ModelLabFillUnitEvent.model_validate({**_identity(row), "exit_code": 0})


def test_a_unit_nobody_takes_is_not_taken_is_named_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, reader, key = _sent_unit(monkeypatch)

    assert _ticked(table, reader, 1000) == []  # the wait starts
    assert _ticked(table, reader, 1000 + _LIMIT - 1) == []
    assert _stored(table, key) == "sent"
    assert _ticked(table, reader, 1000 + _LIMIT) == ["not_taken"]
    assert _ticked(table, reader, 1000 + 2 * _LIMIT) == []
    assert _stored(table, key) == "not_taken"


def test_a_unit_sent_before_a_restart_is_not_taken_is_named_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wait counts from the stored start, also in a process that began later."""
    table, reader, key = _sent_unit(monkeypatch)
    _ticked(table, reader, 1000)

    restarted = _reader(table, monkeypatch)
    assert _ticked(table, restarted, 1000 + _LIMIT - 1) == []
    again = _reader(table, monkeypatch)
    assert _ticked(table, again, 1000 + _LIMIT) == ["not_taken"]
    assert _ticked(table, again, 1000 + _LIMIT + 1) == []
    assert StateIoCodec().decode(table.rows[key][0]).waiting_since == 1000


def test_a_stop_longer_than_the_limit_is_not_taken_is_named_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a stored start the first tick after the stop ends the wait; with none it starts it."""
    table, reader, key = _sent_unit(monkeypatch)
    _ticked(table, reader, 1000)
    assert _ticked(table, _reader(table, monkeypatch), 1000 + 9 * _LIMIT) == [
        "not_taken"
    ]

    unstarted, _, other = _sent_unit(monkeypatch)
    assert _ticked(unstarted, _reader(unstarted, monkeypatch), 9000) == []
    row = StateIoCodec().decode(unstarted.rows[other][0])
    assert (row.state, row.waiting_since) == ("sent", 9000)
    assert _stored(table, key) == "not_taken"


@pytest.mark.parametrize("after_restart", [False, True], ids=["same", "restart"])
def test_a_unit_taken_in_time_is_not_taken_is_named_never(
    after_restart: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, reader, key = _sent_unit(monkeypatch)
    assert _ticked(table, reader, 1000) == []
    if after_restart:
        reader = _reader(table, monkeypatch)
    assert _fold(table, _taken(key)) is not None

    assert _ticked(table, reader, 1000 + 10 * _LIMIT) == []
    assert _stored(table, key) == "taken"
    ended = _fold(table, _receipt(table, key))
    assert ended is not None
    assert ended.state == "finished"
    assert reader.handle(_tick(1000 + 20 * _LIMIT)).events == ()


def test_two_readers_of_one_tick_make_one_not_taken_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, first, _ = _sent_unit(monkeypatch)
    second = _reader(table, monkeypatch)
    _ticked(table, first, 1000)

    tick = _tick(1000 + _LIMIT)
    checks = [*first.handle(tick).events, *second.handle(tick).events]
    said = [_fold(table, check) for check in checks]

    assert len(checks) == 2
    assert [state.state for state in said if state is not None] == ["not_taken"]


@pytest.mark.parametrize("late", ["taken", "receipt"])
def test_a_late_answer_leaves_not_taken_is_named_and_not_started(
    late: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, reader, key = _sent_unit(monkeypatch)
    _ticked(table, reader, 1000)
    _ticked(table, reader, 1000 + _LIMIT)

    event = _taken(key) if late == "taken" else _receipt(table, key)
    assert _fold(table, event) is None
    assert _stored(table, key) == "not_taken"


@pytest.mark.parametrize(
    ("fields", "noted"),
    [
        pytest.param(
            {"status": "completed", "exit_code": 0},
            "a result arrived after not_taken: finished, exit code 0",
            id="finished",
        ),
        pytest.param(
            {"error_message": "boom"},
            "a result arrived after not_taken: failed: boom",
            id="failed",
        ),
        pytest.param(
            {"status": "refused"},
            "a result arrived after not_taken: refused",
            id="refused",
        ),
    ],
)
def test_a_late_result_is_written_beside_not_taken_is_named(
    fields: dict[str, object], noted: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, reader, key = _sent_unit(monkeypatch)
    _ticked(table, reader, 1000)
    _ticked(table, reader, 1000 + _LIMIT)
    stored = StateIoCodec().decode(table.rows[key][0])
    late = ModelLabFillUnitEvent.model_validate({**_identity(stored), **fields})

    assert _fold(table, late) is None
    row, version = StateIoCodec().decode(table.rows[key][0]), table.rows[key][1]
    assert (row.state, row.detail, row.exit_code) == ("not_taken", noted, None)
    assert _fold(table, late) is None
    assert table.rows[key][1] == version


def test_a_tick_older_than_the_row_asks_nothing_so_not_taken_is_named_never_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, reader, key = _sent_unit(monkeypatch)

    assert reader.handle(_tick(_ROW_AT - 1)).events == ()
    row = StateIoCodec().decode(table.rows[key][0])
    assert (row.state, row.waiting_since) == ("sent", -1)
    assert len(reader.handle(_tick(_ROW_AT)).events) == 1


def test_without_the_stored_limit_not_taken_is_named_as_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("KIND", "ADDRESS", "PORT", "DATABASE", "KEY_PREFIX", "LOGIN"):
        monkeypatch.delenv(f"ONEX_SETTINGS_STORE_{name}", raising=False)
    table = _Table()
    assert _fold(table, _planned({**_ITEM, "workUnit": _UNIT})) is not None
    reader = _reader(table, monkeypatch, limit=None)

    with pytest.raises(ValueError, match=r"not_taken_after_seconds"):
        reader.handle(_tick(1000))


class _Cursor:
    def __init__(self, seen: list[tuple[str, tuple[object, ...]]]) -> None:
        self._seen = seen

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, sql: str, params: tuple[object, ...]) -> None:
        self._seen.append((sql, params))

    def fetchall(self) -> list[tuple[str]]:
        return [("lf-1",)]


class _Connection:
    closed = 0

    def __init__(self) -> None:
        self.seen: list[tuple[str, tuple[object, ...]]] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self.seen)


def test_the_reader_asks_for_sent_rows_not_newer_than_the_tick_not_taken_is_named() -> (
    None
):
    connection = _Connection()
    reader = PostgresWaitingUnitReader(connect=lambda: connection)
    at = datetime.fromtimestamp(1000, tz=UTC)

    assert reader.waiting(at) == ("lf-1",)
    assert connection.seen == [
        (
            "SELECT plan_unit_key FROM lab_fill_workflow_state "
            "WHERE state = %s AND created_at <= %s ORDER BY plan_unit_key",
            ("sent", at),
        )
    ]


def test_the_declared_topics_carry_the_not_taken_is_named_route() -> None:
    effect = _contract("node_lab_work_unit_effect")
    reducer = _contract("node_lab_fill_unit_reducer")["event_bus"]
    orchestrator = _contract("node_lab_fill_orchestrator")["event_bus"]
    reading = _contract("node_lab_fill_waiting_effect")["event_bus"]
    assert isinstance(reducer, dict)
    assert isinstance(orchestrator, dict)
    assert isinstance(reading, dict)

    assert _need(effect, "unit_taken_topic") in reducer["subscribe_topics"]
    assert _check_due_topic() in reducer["subscribe_topics"]
    assert reading["subscribe_topics"] == ["onex.intent.platform.runtime-tick.v1"]
    assert (
        "onex.intent.platform.runtime-tick.v1" not in orchestrator["subscribe_topics"]
    )
    assert _check_due_topic() not in orchestrator["publish_topics"]
    assert _check_due_topic() == "onex.evt.omnimarket.lab-fill-unit-check-due.v1"


def test_another_revision_has_its_own_one_start_after_restart() -> None:
    table = _Table()
    sent = ["ModelLabFillUnitDispatched", "ModelLabWorkUnitRequest"]
    later = {**_UNIT, "commit_sha": "2" * 40}

    assert _start(table, _planned({**_ITEM, "workUnit": _UNIT})) == sent
    assert _start(table, _planned({**_ITEM, "workUnit": later})) == sent
    # Another host is the same unit: it keeps its first assignment (OMN-28560).
    assert _start(table, _planned({**_ITEM, "host": "h2", "workUnit": _UNIT})) == []
    assert len(table.rows) == 2


def test_items_behind_a_repeated_one_get_their_one_start_after_restart() -> None:
    first = {**_ITEM, "workUnit": _UNIT}
    other = {**_ITEM, "lane": "lab-fill-omn2-0101", "workUnit": _UNIT}

    events = HandlerLabFillFireHeadroom().handle(_plan(first, first, other)).events

    assert [e.payload.command.lane for e in events] == [
        _ITEM["lane"],
        other["lane"],
    ]


@pytest.mark.parametrize(
    "state", ["taken", "not_taken", "finished", "failed", "refused"]
)
def test_only_a_sent_state_makes_one_start_after_restart(state: str) -> None:
    planned = _event(_planned({**_ITEM, "workUnit": _UNIT}))
    said = ModelLabFillUnitState(
        work_unit_id=planned.work_unit_id,
        lane="lab-fill-omn1-0101",
        ticket="OMN-1",
        host="h1",
        state=state,
        command=planned.command,
    )

    assert HandlerLabFillUnitStart().handle(said).events == ()


def test_each_item_with_no_start_of_its_own_is_refused_is_recorded() -> None:
    other = {**_ITEM, "lane": "lab-fill-omn2-0101"}
    items: tuple[object, ...] = (_ITEM, other, None, "", {})

    events = HandlerLabFillFireHeadroom().handle(_plan(*items)).events

    assert [e.event_type for e in events] == [_topic("refused_topic")] * len(items)
    assert len({e.payload.work_unit_id for e in events}) == len(items)
    named = events[0].payload
    assert (named.lane, named.ticket, named.host) == (
        _ITEM["lane"],
        _ITEM["ticket"],
        _ITEM["host"],
    )


@pytest.mark.parametrize("later", ["taken", "receipt", "tick"])
def test_a_stored_refusal_keeps_its_reason_so_it_is_refused_is_recorded(
    later: str,
) -> None:
    events = HandlerLabFillFireHeadroom().handle(_plan(_ITEM)).events
    table = _Table()
    stored = _fold(table, events[0].payload)
    assert stored is not None
    key = stored.work_unit_id
    before = table.rows[key]
    row = StateIoCodec().decode(before[0])
    assert (row.state, row.detail) == ("refused", "the planned item names no work unit")

    event: object = {
        "taken": _taken(key),
        "receipt": ModelLabFillUnitEvent(
            work_unit_id=key, host="h1", status="completed", exit_code=0
        ),
        "tick": ModelLabFillUnitCheckDue(
            work_unit_id=key, tick_now=10_000, limit_seconds=_LIMIT
        ),
    }[later]
    assert _fold(table, event) is None
    assert table.rows[key] == before


def test_a_refusal_never_replaces_a_sent_row_so_refused_is_recorded_beside_it() -> None:
    table = _Table()
    state = _fold(table, _planned({**_ITEM, "workUnit": _UNIT}))
    assert state is not None
    before = table.rows[state.work_unit_id]
    refusal = ModelLabFillUnitEvent(
        work_unit_id=state.work_unit_id, refused_reason="a later refusal"
    )

    assert _fold(table, refusal) is None
    assert table.rows[state.work_unit_id] == before


class _BrokenConnection(_Connection):
    def cursor(self) -> _Cursor:
        raise OSError("the table is gone")


def test_an_unreadable_table_is_said_aloud_before_not_taken_is_named() -> None:
    connections = [_BrokenConnection(), _Connection()]
    reader = PostgresWaitingUnitReader(connect=lambda: connections.pop(0))
    at = datetime.fromtimestamp(1000, tz=UTC)

    with pytest.raises(OSError, match="the table is gone"):
        reader.waiting(at)
    assert reader.waiting(at) == ("lf-1",)


def test_the_tick_time_decides_when_not_taken_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, reader, key = _sent_unit(monkeypatch)
    at = datetime.fromtimestamp(1000, tz=UTC)
    late = _tick(1000).model_copy(
        update={"scheduled_at": datetime.fromtimestamp(5000, tz=UTC)}
    )
    assert late.now == at

    (check,) = reader.handle(late).events
    assert check.tick_now == 1000
    _fold(table, check)
    started = table.rows[key]
    _ticked(table, reader, 1001)
    assert table.rows[key] == started, "a tick inside the wait rewrote the row"
