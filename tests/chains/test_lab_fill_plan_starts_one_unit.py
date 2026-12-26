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
from omnimarket.models.model_lab_fill_work_unit import ModelLabFillUnitState
from omnimarket.nodes.node_lab_fill_orchestrator.handlers import (
    handler_lab_fill_unit_start as unit_start,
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
    StateIoCodec,
    stage_row,
)
from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitTaken,
)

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
        event = ModelLabFillUnitEvent.model_validate(
            {"work_unit_id": sent.plan_unit_key, **fields}
        )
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


# A limit for these cases only; the running value is read from the settings store.
_LIMIT = 300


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


def _orchestrator(
    monkeypatch: pytest.MonkeyPatch, limit: int | None = _LIMIT
) -> HandlerLabFillUnitStart:
    """One process with its own registry; units are remembered at second 100."""
    monkeypatch.setattr(unit_start, "_WAITING", {})
    monkeypatch.setattr(
        unit_start, "_utc_now", lambda: datetime.fromtimestamp(100, tz=UTC)
    )
    if limit is not None:
        monkeypatch.setattr(unit_start, "load_not_taken_limit", lambda: limit)
    return HandlerLabFillUnitStart()


def _sent_unit(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Table, HandlerLabFillUnitStart, str]:
    """A unit whose command went out, and the orchestrator that remembers it."""
    table = _Table()
    orchestrator = _orchestrator(monkeypatch)
    state = _fold(table, _planned({**_ITEM, "workUnit": _UNIT}))
    assert state is not None
    orchestrator.handle(state)
    return table, orchestrator, state.work_unit_id


def _ticked(
    table: _Table, orchestrator: HandlerLabFillUnitStart, seconds: int
) -> list[str]:
    """One tick through both nodes: the states it made the reducer say."""
    said: list[str] = []
    for envelope in orchestrator.handle(_tick(seconds)).events:
        assert envelope.event_type == _topic("check_due_topic")
        state = _fold(table, envelope.payload)
        if state is not None:
            said.append(state.state)
            assert orchestrator.handle(state).events == ()
    return said


def _stored(table: _Table, key: str) -> str:
    return StateIoCodec().decode(table.rows[key][0]).state


def _taken(key: str) -> ModelLabWorkUnitTaken:
    return ModelLabWorkUnitTaken(work_unit_id=key, taken_by="h1")


def _receipt(key: str) -> ModelLabFillUnitEvent:
    return ModelLabFillUnitEvent(work_unit_id=key, status="completed", exit_code=0)


def test_a_unit_nobody_takes_is_not_taken_is_named_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, orchestrator, key = _sent_unit(monkeypatch)

    assert _ticked(table, orchestrator, 1000) == []  # the wait starts
    assert _ticked(table, orchestrator, 1000 + _LIMIT - 1) == []
    assert _stored(table, key) == "sent"
    assert _ticked(table, orchestrator, 1000 + _LIMIT) == ["not_taken"]
    assert _ticked(table, orchestrator, 1000 + 2 * _LIMIT) == []
    assert _stored(table, key) == "not_taken"


def test_a_unit_taken_in_time_is_not_taken_is_named_never(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, orchestrator, key = _sent_unit(monkeypatch)
    assert _ticked(table, orchestrator, 1000) == []
    state = _fold(table, _taken(key))
    assert state is not None
    orchestrator.handle(state)

    assert _ticked(table, orchestrator, 1000 + 10 * _LIMIT) == []
    assert _stored(table, key) == "taken"
    ended = _fold(table, _receipt(key))
    assert ended is not None
    assert ended.state == "finished"


@pytest.mark.parametrize("late", [_taken, _receipt], ids=["taken", "receipt"])
def test_a_late_answer_leaves_not_taken_is_named_and_not_started(
    late: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    table, orchestrator, key = _sent_unit(monkeypatch)
    _ticked(table, orchestrator, 1000)
    _ticked(table, orchestrator, 1000 + _LIMIT)
    assert callable(late)

    assert _fold(table, late(key)) is None
    assert _stored(table, key) == "not_taken"


def test_an_old_tick_does_not_start_the_wait_is_not_taken_is_named_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    table, orchestrator, key = _sent_unit(monkeypatch)

    assert _ticked(table, orchestrator, 50) == []
    row = StateIoCodec().decode(table.rows[key][0])
    assert (row.state, row.waiting_since) == ("sent", -1)


def test_the_wait_is_stored_so_not_taken_is_named_by_another_reducer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reducer is built anew for each message; the wait's start is in the row."""
    table, orchestrator, key = _sent_unit(monkeypatch)
    _ticked(table, orchestrator, 1000)

    row = StateIoCodec().decode(table.rows[key][0])
    assert (row.state, row.waiting_since) == ("sent", 1000)


def test_without_the_stored_limit_not_taken_is_named_as_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("KIND", "ADDRESS", "PORT", "DATABASE", "KEY_PREFIX", "LOGIN"):
        monkeypatch.delenv(f"ONEX_SETTINGS_STORE_{name}", raising=False)
    table = _Table()
    orchestrator = _orchestrator(monkeypatch, limit=None)
    state = _fold(table, _planned({**_ITEM, "workUnit": _UNIT}))
    assert state is not None
    orchestrator.handle(state)

    with pytest.raises(ValueError, match=r"not_taken_after_seconds"):
        orchestrator.handle(_tick(1000))


def test_the_declared_topics_carry_the_not_taken_is_named_route() -> None:
    effect = _contract("node_lab_work_unit_effect")
    reducer = _contract("node_lab_fill_unit_reducer")["event_bus"]
    orchestrator = _contract("node_lab_fill_orchestrator")["event_bus"]
    assert isinstance(reducer, dict)
    assert isinstance(orchestrator, dict)

    assert _need(effect, "unit_taken_topic") in reducer["subscribe_topics"]
    assert _topic("check_due_topic") in reducer["subscribe_topics"]
    assert _topic("check_due_topic") in orchestrator["publish_topics"]
