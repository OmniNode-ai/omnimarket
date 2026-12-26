# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A decided lab-fill plan sends one unit command or records why not (OMN-28431).

Cases whose right answer is written down before the run: the item of ``_ITEM`` with
``_UNIT`` must send one command to host h1; the same item without ``_UNIT`` must be
recorded as refused. An input the test cannot read makes the case "not judged".
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_lab_fill_fire_headroom import ModelLabFillDecidedRecord
from omnimarket.nodes.node_lab_fill_orchestrator.handlers.handler_lab_fill_fire_headroom import (
    HandlerLabFillFireHeadroom,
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


def test_a_plan_delivered_twice_starts_one_unit() -> None:
    handler = HandlerLabFillFireHeadroom()
    plan = _plan({**_ITEM, "workUnit": _UNIT})
    first = handler.handle(plan).events
    again = handler.handle(plan).events

    commands = [e for e in first if e.event_type == _topic("command_topic")]
    assert len(commands) == 1
    assert commands[0].payload.target_host == _need(_ITEM, "host")
    assert commands[0].payload.commit_sha == _need(_UNIT, "commit_sha")
    assert [e.event_type for e in first] == [
        _topic("dispatched_topic"),
        _topic("command_topic"),
    ]
    assert again == ()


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
        _topic("dispatched_topic"),
        _topic("command_topic"),
    ]


def test_a_sent_unit_is_not_shown_as_started_and_its_end_is_folded() -> None:
    from omnimarket.nodes.node_lab_fill_unit_reducer.handlers.handler_lab_fill_unit_reducer import (
        HandlerLabFillUnitReducer,
        ModelLabFillUnitEvent,
    )

    reducer = HandlerLabFillUnitReducer()

    def state(**fields: object) -> str | None:
        event = ModelLabFillUnitEvent.model_validate(
            {"work_unit_id": "lf-12345678", **fields}
        )
        result = reducer.handle(event)
        return None if result is None else result.state

    assert state(dispatched_to="h1") == "sent"
    assert state(refused_reason="the planned item names no work unit") == "refused"
    assert state(status="completed", exit_code=0) == "finished"
    assert state(status="completed", exit_code=1) == "failed"
    assert state(status="timed_out") == "failed"
    assert state(status="infra_error") == "failed"
    assert state(status="refused") == "refused"
    assert state(error_message="boom") == "failed"
    assert state(work_unit_id="someone-elses", status="completed") is None
