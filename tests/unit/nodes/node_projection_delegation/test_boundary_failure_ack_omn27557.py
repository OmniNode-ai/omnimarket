# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A boundary failure terminal is acknowledged before any pool open, dispatch or dead letter route (OMN-27557).

On the dev runtime the delegation projection group read 113 of 113 events on
``delegate-skill-failed.v1`` as failure terminals (``failure_code``
``ONEX_CORE_345`` or ``ONEX_CORE_095``, no ``task_type``). Each opened a pool,
failed a dispatch and routed to the dead letter topic. The recorded shape below
is that terminal: no ``failure_class`` of ``publisher_malformed``, so the
earlier keyed skips (OMN-18389, OMN-27387) did not name it.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.boundary_failure_terminal import (
    acknowledge_boundary_failure_terminal,
    acknowledged_boundary_failure_counts,
    is_boundary_failure_terminal,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
)
from tests.test_omn21326_delegation_budget_readings_writer import _Db, _writer
from tests.test_omn27387_budget_readings_malformed_command_terminal import (
    FAILED_TOPIC,
    RECORDED_PAYLOAD,
    _kernel_seam_delivery,
)

pytestmark = pytest.mark.unit

#: A refused-command terminal that carries a failure code and nothing that names a class.
BOUNDARY_FAILURE: dict[str, Any] = {
    "correlation_id": "b1c7b3b2-5a53-4a43-9b0e-1c7d6a1f2e10",
    "status": "failed",
    "failure_code": "ONEX_CORE_095",
    "failure_reason": "handler refused the command",
}


class _CountingDb(_Db):
    def __init__(self) -> None:
        super().__init__()
        self.connects = 0

    async def connect(self) -> None:
        self.connects += 1


def test_boundary_failure_ack_names_a_failure_code_with_no_task_type() -> None:
    assert is_boundary_failure_terminal(_kernel_seam_delivery(BOUNDARY_FAILURE))
    assert is_boundary_failure_terminal(
        _kernel_seam_delivery({**BOUNDARY_FAILURE, "failure_code": "ONEX_CORE_345"})
    )


def test_boundary_failure_ack_never_names_a_delegation_terminal() -> None:
    with_task_type = {**BOUNDARY_FAILURE, "task_type": "research"}
    no_code = {k: v for k, v in BOUNDARY_FAILURE.items() if k != "failure_code"}
    blank_code = {**BOUNDARY_FAILURE, "failure_code": "  "}
    for payload in (with_task_type, no_code, blank_code):
        assert not is_boundary_failure_terminal(_kernel_seam_delivery(payload))


def test_boundary_failure_ack_counts_each_terminal() -> None:
    before = acknowledged_boundary_failure_counts().get("probe:ONEX_CORE_095", 0)
    for _ in range(3):
        assert acknowledge_boundary_failure_terminal(BOUNDARY_FAILURE, node="probe")
    assert not acknowledge_boundary_failure_terminal(
        {**BOUNDARY_FAILURE, "task_type": "research"}, node="probe"
    )
    after = acknowledged_boundary_failure_counts()["probe:ONEX_CORE_095"]
    assert after == before + 3


def test_boundary_failure_ack_budget_readings_opens_no_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _CountingDb()
    out = _writer(db, monkeypatch).handle(_kernel_seam_delivery(BOUNDARY_FAILURE))
    assert out == {"rows_upserted": 0, "row": None}
    assert db.connects == 0
    assert db.calls == []


def test_boundary_failure_ack_budget_readings_still_writes_a_delegation_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Positive control: the same wire shape with a task_type opens the pool and writes.
    db = _CountingDb()
    payload = {**RECORDED_PAYLOAD, "task_type": "research"}
    out = _writer(db, monkeypatch).handle(_kernel_seam_delivery(payload))
    assert out["rows_upserted"] == 1
    assert db.connects == 1


def test_boundary_failure_ack_runtime_writer_never_reaches_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = DelegationProjectionWriter(ModelONEXContainer())

    def _refuse(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("the delivery host (pool, producer, dispatch) was reached")

    monkeypatch.setattr(writer._host, "deliver", _refuse)
    delivery = {
        **BOUNDARY_FAILURE,
        "_topic": FAILED_TOPIC,
        "_partition": 0,
        "_offset": 7,
    }
    assert writer.handle(delivery) == {"projected": True}
    assert writer._host.thread is None


def test_boundary_failure_ack_runtime_writer_hands_a_delegation_terminal_to_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writer = DelegationProjectionWriter(ModelONEXContainer())
    seen: list[str] = []

    def _deliver(topic: str, data: dict[str, Any], meta: object) -> bool:
        seen.append(topic)
        return True

    monkeypatch.setattr(writer._host, "deliver", _deliver)
    delivery = {
        **BOUNDARY_FAILURE,
        "task_type": "research",
        "_topic": FAILED_TOPIC,
        "_partition": 0,
        "_offset": 8,
    }
    assert writer.handle(delivery) == {"projected": True}
    assert seen == [FAILED_TOPIC]


def test_boundary_failure_ack_dispatch_path_answers_before_it_reads_the_database() -> (
    None
):
    handler = HandlerProjectionDelegation.__new__(HandlerProjectionDelegation)
    out = handler.handle({**BOUNDARY_FAILURE, "_event_type": "delegate-skill-failed"})
    assert out["rows_upserted"] == 0


def _duration_lines(caplog: pytest.LogCaptureFixture, node: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if "handler_duration_ms=" in r.getMessage()
        and f"node={node} " in r.getMessage()
    ]


def test_boundary_failure_ack_logs_one_duration_on_each_path(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="omnimarket.handlers.delivery_timing")

    writer = DelegationProjectionWriter(ModelONEXContainer())
    delivery = {**BOUNDARY_FAILURE, "_topic": FAILED_TOPIC, "_partition": 0}
    assert writer.handle({**delivery, "_offset": 9}) == {"projected": True}
    assert writer._host.thread is None
    assert len(_duration_lines(caplog, "DelegationProjectionWriter")) == 1

    db = _CountingDb()
    _writer(db, monkeypatch).handle(_kernel_seam_delivery(BOUNDARY_FAILURE))
    assert db.connects == 0
    readings = "node_projection_delegation_budget_readings"
    assert len(_duration_lines(caplog, readings)) == 1

    handler = HandlerProjectionDelegation.__new__(HandlerProjectionDelegation)
    handler.handle({**BOUNDARY_FAILURE, "_event_type": "delegate-skill-failed"})
    assert len(_duration_lines(caplog, "node_projection_delegation_dispatch")) == 1
