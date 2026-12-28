# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The schedule verb retires the schedule its source names and leaves the others (OMN-28029)."""

from __future__ import annotations

import pytest
from temporalio.service import RPCError, RPCStatusCode

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lab_fill_temporal

pytestmark = pytest.mark.unit

LANE_QUEUE = "lane-queue-fill-every-10m"
LAB_FILL = "lab-fill-every-20m"


class _Handle:
    def __init__(self, server: _Server, schedule_id: str) -> None:
        self._server = server
        self._id = schedule_id

    async def delete(self) -> None:
        if self._id not in self._server.schedules:
            raise RPCError("schedule not found", RPCStatusCode.NOT_FOUND, b"")
        self._server.schedules.remove(self._id)
        self._server.deleted.append(self._id)


class _Server:
    """A Temporal server that holds schedule ids and records each delete."""

    def __init__(self, *schedules: str) -> None:
        self.schedules = list(schedules)
        self.deleted: list[str] = []

    def get_schedule_handle(self, schedule_id: str) -> _Handle:
        return _Handle(self, schedule_id)


def _serve(monkeypatch: pytest.MonkeyPatch, server: _Server) -> None:
    async def client(target: str, namespace: str) -> _Server:
        return server

    monkeypatch.setattr(runtime_lab_fill_temporal, "_client", client)


@pytest.mark.asyncio
async def test_retire_schedule_deletes_the_named_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server(LANE_QUEUE)
    _serve(monkeypatch, server)
    outcome = await runtime_lab_fill_temporal.retire_schedule(
        "127.0.0.1:7233", "default", LANE_QUEUE
    )
    assert outcome == "retired"
    assert server.deleted == [LANE_QUEUE]


@pytest.mark.asyncio
async def test_retire_schedule_of_an_absent_schedule_says_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server()
    _serve(monkeypatch, server)
    outcome = await runtime_lab_fill_temporal.retire_schedule(
        "127.0.0.1:7233", "default", LANE_QUEUE
    )
    assert outcome == "absent"
    assert server.deleted == []


def test_retire_schedule_verb_prints_what_it_did_and_ends_zero(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _serve(monkeypatch, _Server(LANE_QUEUE))
    code = runtime_lab_fill_temporal.main(
        ["schedule", "--retire", "--source", "lane-queue", "--registry-root", "/omni"]
    )
    assert code == 0
    assert capsys.readouterr().out.strip() == f"retired {LANE_QUEUE}"


def test_retire_leaves_other_schedule(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server(LANE_QUEUE, LAB_FILL)
    _serve(monkeypatch, server)
    code = runtime_lab_fill_temporal.main(
        ["schedule", "--retire", "--source", "lane-queue", "--registry-root", "/omni"]
    )
    assert code == 0
    assert server.deleted == [LANE_QUEUE]
    assert server.schedules == [LAB_FILL]


def test_retire_of_the_lab_fill_source_names_the_lab_fill_schedule(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server(LANE_QUEUE, LAB_FILL)
    _serve(monkeypatch, server)
    code = runtime_lab_fill_temporal.main(
        ["schedule", "--retire", "--registry-root", "/omni"]
    )
    assert code == 0
    assert server.deleted == [LAB_FILL]
    assert server.schedules == [LANE_QUEUE]
