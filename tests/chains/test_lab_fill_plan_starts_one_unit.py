# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A decided lab-fill plan sends one unit command, once, or records why not (OMN-28431).

Cases whose right answer is written down before the run: the item of ``_ITEM`` with
``_UNIT`` must send one command to host h1; the same item without ``_UNIT`` must be
recorded as refused. An input the test cannot read makes the case "not judged".
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)

from omnimarket.models.model_lab_fill_fire_headroom import ModelLabFillDecidedRecord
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
