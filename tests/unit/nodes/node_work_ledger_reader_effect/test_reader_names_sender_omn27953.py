# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reader run names itself as the sender of every ledger-query request it makes (OMN-27953).

The reader is the one process every ledger read goes through, and each run is named (``--reader
ledger-msg-inbox``). The name goes onto each request, on the bus session route and on the command
route alike, so the member's counting line tells one reader from another. The lane that runs the
reader is part of the name, so the lane that asks every minute is read too.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.models.work_ledger_query import ModelWorkLedgerQueryRequest
from omnimarket.nodes.node_work_ledger_reader_effect.adapters import (
    BusSessionPointRead,
    build_point_read,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.point_read_adapters import (
    CommandPointRead,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    ModelBusSessionReadRoute,
    ModelPointQuery,
)
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    reader_sender,
)

pytestmark = pytest.mark.unit

SENDER = "reader:ledger-msg-inbox@lane-a"


class RecordingClient:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    async def __aenter__(self) -> RecordingClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        return None

    async def query(
        self, request: dict[str, Any], *, timeout_s: float
    ) -> dict[str, Any]:
        self.requests.append(request)
        return {
            "correlation_id": request["correlation_id"],
            "query": request["query"],
            "status": "ok",
            "matched": 0,
            "open_claims": [],
        }


def test_the_sender_is_the_reader_and_the_lane_that_runs_it() -> None:
    assert reader_sender("ledger-msg-inbox", "lane-a") == SENDER


def test_a_run_with_no_lane_is_named_by_the_reader_alone() -> None:
    assert reader_sender("landing-metrics", None) == "reader:landing-metrics"
    assert reader_sender("landing-metrics", "  ") == "reader:landing-metrics"


def test_the_bus_session_route_stamps_the_sender() -> None:
    client = RecordingClient()
    port = BusSessionPointRead(
        lambda: client, 30, new_id=lambda: str(uuid.uuid4()), sender=SENDER
    )
    port.read(ModelPointQuery(query="open-claims"))
    port.close()
    sent = client.requests[0]
    assert sent["sender"] == SENDER
    # The stamped request is one the member's own model accepts.
    assert ModelWorkLedgerQueryRequest.model_validate(sent).sender == SENDER


def test_the_bus_session_route_stamps_nothing_when_no_sender_is_named() -> None:
    client = RecordingClient()
    port = BusSessionPointRead(lambda: client, 30)
    port.read(ModelPointQuery(query="open-claims"))
    port.close()
    assert "sender" not in client.requests[0]


def test_the_command_route_stamps_the_sender_on_the_stdin_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        seen["input"] = json.loads(kwargs["input"])
        answer = {
            "correlation_id": seen["input"]["correlation_id"],
            "query": "open-claims",
            "status": "ok",
            "matched": 0,
            "open_claims": [],
        }
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer))

    monkeypatch.setattr(subprocess, "run", fake_run)
    CommandPointRead(["onex", "ledger", "query", "--stdin"], 30, sender=SENDER).read(
        ModelPointQuery(query="open-claims")
    )
    assert seen["input"]["sender"] == SENDER


def test_build_point_read_carries_the_sender_to_the_port() -> None:
    route = ModelBusSessionReadRoute(
        kind="bus-session", bus_lane="dev", timeout_seconds=30
    )
    port = build_point_read(route, sender=SENDER)
    assert isinstance(port, BusSessionPointRead)
    assert port.sender == SENDER
