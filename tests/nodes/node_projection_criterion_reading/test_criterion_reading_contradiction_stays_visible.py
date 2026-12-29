# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28328 AC6: another payload under a stored key stays visible, and a row stored before never counts as met."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from omnimarket.models.criterion_reading import ModelCriterionReading
from omnimarket.nodes.node_projection_criterion_reading.handlers import (
    handler_criterion_reading_writer as writer_module,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    read_criterion_readings,
)

from ..node_criterion_reading_publish_effect.test_criterion_reading_control_and_own_run import (
    CONTROL,
    ON,
    Bus,
    Store,
    request,
    send,
)
from .test_golden_chain_criterion_reading_projection import _Db, _project, _Writer

pytestmark = pytest.mark.unit

KEY = UUID("0f8fad5b-d9cb-469f-a165-70867728950e")


async def _payload(**over: Any) -> bytes:
    bus = Bus()
    await send(bus, request(**over), store=Store(ON))
    return bus.sent[0][2]


async def _negative(verdict: str = "not_met", **over: Any) -> bytes:
    bus = Bus()
    await send(bus, request(verdict=verdict, correlation_id=KEY, **over))
    return bus.sent[0][2]


def _rows(writer: _Writer) -> list[dict[str, Any]]:
    return [json.loads(value)["row"] for _, value in writer.snapshots]


def _read(writer: _Writer) -> ModelCriterionReading:
    (reading,) = read_criterion_readings("OMN-1", [writer.snapshots[-1][1]])
    return reading


async def test_round_trip_keeps_the_control_to_the_readers_row() -> None:
    payload = await _payload(**CONTROL)
    writer = _Writer(_Db())
    await _project(writer, payload, 0)
    reading = _read(writer)
    assert reading.verdict.value == "met"
    assert reading.control_command == CONTROL["control_command"]
    assert reading.control_line == CONTROL["control_line"]
    assert reading.contradicted_by is None
    assert _rows(writer)[0]["control_kept"] is True


async def test_red_after_green_is_the_newest_reading() -> None:
    green = await _payload(**CONTROL)
    red = await _payload(
        verdict="not_met", read_at="2026-12-26T13:00:00Z", reader_run="run-1"
    )
    writer = _Writer(_Db())
    await _project(writer, green, 0)
    await _project(writer, red, 1)
    readings = read_criterion_readings("OMN-1", [v for _, v in writer.snapshots])
    assert max(readings, key=lambda r: r.read_at).verdict.value == "not_met"


async def test_met_without_a_control_then_silence_is_never_met() -> None:
    bus = Bus()
    await send(bus, request(), store=Store(ON))
    writer = _Writer(_Db())
    await _project(writer, bus.sent[0][2], 0)
    reading = _read(writer)
    assert reading.verdict.value == "could_not_read"
    assert reading.refusal == "control_missing"


async def test_a_control_held_back_by_the_setting_is_not_stored_as_met() -> None:
    bus = Bus()
    await send(bus, request(**CONTROL))
    writer = _Writer(_Db())
    await _project(writer, bus.sent[0][2], 0)
    assert _rows(writer)[0]["verdict"] == "could_not_read"
    assert _rows(writer)[0]["refusal"] == "control_missing"


async def test_another_payload_under_the_same_key_is_kept_as_a_contradiction() -> None:
    writer = _Writer(_Db())
    await _project(writer, await _negative(), 0)
    await _project(writer, await _negative("could_not_read"), 1)
    first, second = _rows(writer)
    assert first["contradicted_by"] is None
    assert second["verdict"] == "not_met"
    assert second["contradicted_by"]["verdict"] == "could_not_read"
    assert second["projected_at"] == first["projected_at"]


async def test_old_green_delivered_again_keeps_the_mark() -> None:
    old, other = await _negative(), await _negative("could_not_read")
    db = _Db()
    writer = _Writer(db)
    await _project(writer, old, 0)
    stored_at = db.execute_sync("SELECT projected_at FROM {t}")
    db.execute_sync("UPDATE {t} SET projected_at = '2000-01-01T00:00:00+00:00'")
    await _project(writer, other, 1)
    third = await _negative("not_met", reader_run="run-1", bound_check="x")
    await _project(writer, third, 2)
    await _project(writer, old, 3)
    assert stored_at
    rows = _rows(writer)
    assert rows[-1]["contradicted_by"]["verdict"] == "could_not_read"
    assert rows[-1]["contradicted_by"] == rows[1]["contradicted_by"]
    assert rows[-1]["verdict"] == "not_met"
    assert rows[-1]["projected_at"] == "2000-01-01T00:00:00+00:00"
    assert _read(writer).contradicted_by is not None


@pytest.mark.parametrize("arrival", [(0, 1), (1, 0)])
async def test_equal_stamps_with_different_verdicts_stay_visible(
    arrival: tuple[int, int],
) -> None:
    payloads = [await _negative(), await _negative("could_not_read")]
    writer = _Writer(_Db())
    for offset, index in enumerate(arrival):
        await _project(writer, payloads[index], offset)
    reading = _read(writer)
    assert reading.contradicted_by is not None
    assert reading.contradicted_by["verdict"] != reading.verdict.value


async def test_the_identical_reading_delivered_again_changes_nothing() -> None:
    for payload in (await _negative(), await _payload(**CONTROL)):
        db = _Db()
        writer = _Writer(db)
        await _project(writer, payload, 0)
        await _project(writer, payload, 1)
        first, second = _rows(writer)
        assert first == second
        assert second["contradicted_by"] is None


@pytest.mark.parametrize("verdict", ["met", "not_met"])
async def test_a_row_stored_before_is_marked_and_never_met(verdict: str) -> None:
    bus = Bus()
    await send(bus, request(verdict=verdict, correlation_id=KEY))
    event = json.loads(bus.sent[0][2])
    old = {**event["reading"], "verdict": verdict}
    db = _Db()
    db.execute_sync(
        "INSERT INTO {t} (ticket_id, criterion_label, correlation_id, criterion_hash, verdict, revisions,"
        " running_path, running_line, command, expected, read_at, reader_lane, reader_run, reader_started_at,"
        " projected_at, bound_check) VALUES (" + ", ".join("?" * 16) + ")",
        (
            old["ticket_id"],
            old["label"],
            str(KEY),
            old["criterion_hash"],
            verdict,
            json.dumps(old["revisions"]),
            old["running_path"],
            old["running_line"],
            old["command"],
            json.dumps(old["expected"]),
            old["read_at"].replace("Z", "+00:00"),
            old["reader_lane"],
            old["reader_run"],
            old["reader_started_at"].replace("Z", "+00:00"),
            "2026-12-26T12:00:00+00:00",
            "",
        ),
    )
    writer = _Writer(db)
    event["reading"] = old
    await _project(writer, json.dumps(event).encode(), 0)
    (row,) = _rows(writer)
    assert row["control_kept"] is False
    assert row["control_command"] is None
    assert row["contradicted_by"] is None
    assert _read(writer).verdict.value != "met"


def test_an_empty_column_is_served_empty() -> None:
    assert writer_module._served(None) is None
