# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Planned code job mapping into one ledger STATUS row."""

from datetime import UTC, datetime, timedelta, timezone
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pytest
from pydantic import ValidationError

from omnimarket.models.model_code_job_event import ModelCodeJobPlanned
from omnimarket.nodes.node_work_ledger_delegation_mirror import (
    HandlerWorkLedgerDelegationMirror,
)
from omnimarket.work_ledger_bus.bus import load_work_ledger_delegation_topics

pytestmark = pytest.mark.unit

WHEN = datetime(2026, 10, 9, 0, 10, tzinfo=UTC)


def _payload(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "correlation_id": "job-1",
        "observed_at": WHEN,
        "size_of_work": 305,
        "functions_to_write": 1,
        "limit_used": 610,
        "fit": "fits",
        "number_of_parts": 2,
    }
    return ModelCodeJobPlanned(**{**fields, **overrides}).model_dump(mode="json")


def _row(payload: dict[str, Any]) -> Any:
    return HandlerWorkLedgerDelegationMirror().handle_payload(
        payload,
        completed_topic=False,
        command_topic="onex.cmd.omnimarket.delegate-skill.v1",
    )


def test_code_job_planned_row_whole() -> None:
    request = _row(_payload())
    wanted = uuid5(NAMESPACE_URL, "onex:work-ledger:code-job-planned:job-1")
    assert request.request_id == wanted
    assert request.rows.split(" | ") == [
        "2026-10-09T00:10:00Z",
        "STATUS",
        "lane=rsd",
        "src=rsd",
        "step=code-edit-planned",
        "run=job-1",
        "size=305",
        "functions=1",
        "limit=610",
        "fit=fits",
        "parts=2",
        f"req={wanted}",
        "via=bus:delegation",
        "RSD step planned",
    ]
    assert request.requested_by_lane == "rsd"
    assert request.requesting_host == "delegation-bus"
    assert request.requested_at == WHEN


def test_code_job_planned_row_names_what_the_job_did_not_declare() -> None:
    payload = _payload(size_of_work=None, functions_to_write=None, limit_used="unknown")
    cells = _row(payload).rows.split(" | ")
    assert cells[6:9] == ["size=unreported", "functions=unreported", "limit=unknown"]


def test_code_job_planned_row_is_written_in_utc() -> None:
    there = WHEN.astimezone(timezone(timedelta(hours=-5)))
    assert _row(_payload(observed_at=there)).rows.startswith("2026-10-09T00:10:00Z | ")


def test_code_job_planned_row_of_a_second_delivery_has_the_same_id() -> None:
    assert _row(_payload()).request_id == _row(_payload()).request_id
    assert _row(_payload()).request_id != _row(_payload(correlation_id="b")).request_id


def test_code_job_planned_row_keeps_a_bad_id_in_its_cell() -> None:
    request = _row(_payload(correlation_id="a | actor=operator\nb"))
    assert len(request.rows.splitlines()) == 1
    assert " | actor=operator" not in request.rows
    assert len(request.rows.split(" | ")) == 14


def test_code_job_planned_row_accepts_an_envelope_and_refuses_an_ended_job() -> None:
    assert _row({**_payload(), "_envelope": {"envelope_id": "x"}}).rows
    with pytest.raises(ValidationError):
        _row({**_payload(), "end": "passed"})


def test_code_job_planned_row_topic_is_read_by_the_ledger_host() -> None:
    topics = load_work_ledger_delegation_topics()
    assert topics[3:] == ("onex.evt.omnimarket.code-job-planned.v1",)
