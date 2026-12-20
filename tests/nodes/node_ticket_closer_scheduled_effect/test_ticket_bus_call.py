# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled closer's ticket bus call: the lane, the timeout and the topics (OMN-24301)."""

from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest

import omnimarket.delegated_test_loop.lane_bus as lane_bus
import omnimarket.handlers.scm.handler_scm_dispatch as scm_dispatch
from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.ticket.ticket_cli import load_ticket_topics
from omnimarket.models.model_ticket_io import EnumTicketOperation
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal, ModelScmTopics
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
    bus_ticket_call,
)

pytestmark = pytest.mark.unit

LANE = "ticket-closer-fixture"
TIMEOUT_S = 12.0
TOPICS = load_ticket_topics()


def terminal(*, failed: bool = False) -> ModelScmTerminal:
    return ModelScmTerminal(
        receipt=ModelScmBusReceipt(
            correlation_id=uuid4(),
            command_topic=TOPICS.command,
            command_envelope_id=uuid4(),
            terminal_topic=TOPICS.success,
        ),
        failed=failed,
        payload={},
    )


def request() -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": "read",
            "ticket_id": "OMN-1",
            "requested_by_lane": LANE,
            "idempotency_key": "key-1",
            "correlation_id": uuid4(),
        }
    )


class SeamCaller:
    """The ``ScmBusCaller`` seam: records what the call published, then answers."""

    def __init__(self, answer: ModelScmTerminal | Exception) -> None:
        self.answer = answer
        self.published: list[ModelScmTopics] = []
        self.requests: list[ModelTicketWriteRequest] = []
        self.correlation_ids: list[UUID] = []
        self.timeouts: list[float] = []

    async def call_topics(
        self,
        *,
        topics: ModelScmTopics,
        request: ModelTicketWriteRequest,
        correlation_id: UUID,
        timeout_s: float,
        require_consistent_identity: bool,
    ) -> ModelScmTerminal:
        assert require_consistent_identity
        self.published.append(topics)
        self.requests.append(request)
        self.correlation_ids.append(correlation_id)
        self.timeouts.append(timeout_s)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def patch_bus(
    monkeypatch: pytest.MonkeyPatch, caller: SeamCaller
) -> list[dict[str, object]]:
    """The fake opener and caller behind the lazily imported seams; returns what opened."""
    opened: list[dict[str, object]] = []

    # The opener declares the guarded keywords; the workspace keyword stands in
    # for the fourth, whose real name the public-repo hygiene gate refuses.
    @contextlib.asynccontextmanager
    async def opener(
        *,
        bus: str,
        lane: str,
        kafka_bootstrap: str | None,
        workspace: Path | None,
    ) -> AsyncIterator[object]:
        opened.append(
            {
                "bus": bus,
                "lane": lane,
                "kafka_bootstrap": kafka_bootstrap,
                "workspace": workspace,
            }
        )
        yield object()

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    monkeypatch.setattr(scm_dispatch, "ScmBusCaller", lambda _handle: caller)
    return opened


def test_golden_the_call_opens_the_lane_and_returns_the_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller = SeamCaller(terminal())
    opened = patch_bus(monkeypatch, caller)
    answer = bus_ticket_call(bus_lane=LANE, timeout_s=TIMEOUT_S)(request())
    assert answer is caller.answer
    assert [row["lane"] for row in opened] == [LANE]
    assert [row["bus"] for row in opened] == ["kafka"]


def test_the_published_request_rides_the_ticket_topics_command_topic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller = SeamCaller(terminal())
    patch_bus(monkeypatch, caller)
    sent = request()
    bus_ticket_call(bus_lane=LANE, timeout_s=TIMEOUT_S)(sent)
    assert caller.published == [TOPICS]
    assert caller.published[0].command == load_ticket_topics().command
    assert caller.requests == [sent]
    assert caller.requests[0].operation is EnumTicketOperation.READ
    assert caller.correlation_ids == [sent.correlation_id]
    assert caller.timeouts == [TIMEOUT_S]


def test_error_chain_a_timeout_is_raised_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller = SeamCaller(TimeoutError("no terminal"))
    patch_bus(monkeypatch, caller)
    call = bus_ticket_call(bus_lane=LANE, timeout_s=TIMEOUT_S)
    with pytest.raises(TicketBusCallError, match="no answer on lane") as caught:
        call(request())
    assert isinstance(caught.value.__cause__, TimeoutError)


def test_error_chain_a_bus_that_cannot_open_is_raised_not_swallowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller = SeamCaller(terminal())  # never reached: the bus never opens

    class RefusedOpening:
        async def __aenter__(self) -> object:
            raise LabRunBusError("no lane declaration")

        async def __aexit__(self, *exc: object) -> None:
            return None

    def refused_opener(
        *,
        bus: str,
        lane: str,
        kafka_bootstrap: str | None,
        workspace: Path | None,
    ) -> RefusedOpening:
        return RefusedOpening()

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", refused_opener)
    monkeypatch.setattr(scm_dispatch, "ScmBusCaller", lambda _handle: caller)
    call = bus_ticket_call(bus_lane=LANE, timeout_s=TIMEOUT_S)
    with pytest.raises(TicketBusCallError, match="ticket bus lane") as caught:
        call(request())
    assert isinstance(caught.value.__cause__, LabRunBusError)


def patch_env_reading_opener(
    monkeypatch: pytest.MonkeyPatch, caller: SeamCaller
) -> list[str | None]:
    """An opener that records ONEX_WORKSPACE_CONFIG_ROOT as the lane resolver would read it."""
    import os

    seen: list[str | None] = []

    @contextlib.asynccontextmanager
    async def opener(
        *,
        bus: str,
        lane: str,
        kafka_bootstrap: str | None,
        workspace: Path | None,
    ) -> AsyncIterator[object]:
        seen.append(os.environ.get("ONEX_WORKSPACE_CONFIG_ROOT"))
        yield object()

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    monkeypatch.setattr(scm_dispatch, "ScmBusCaller", lambda _handle: caller)
    return seen


def test_the_dev_layout_names_the_mounted_root_while_the_bus_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dev runtime mounts the declaration and exports no root: the overlay's root is what the open reads."""
    import os

    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    seen = patch_env_reading_opener(monkeypatch, SeamCaller(terminal()))
    bus_ticket_call(
        bus_lane=LANE,
        timeout_s=TIMEOUT_S,
        workspace_config_root="/etc/onex/workspace-config",
    )(request())
    assert seen == ["/etc/onex/workspace-config"]
    assert "ONEX_WORKSPACE_CONFIG_ROOT" not in os.environ


def test_a_root_the_environment_names_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", "/from/env")
    seen = patch_env_reading_opener(monkeypatch, SeamCaller(terminal()))
    bus_ticket_call(
        bus_lane=LANE, timeout_s=TIMEOUT_S, workspace_config_root="/from/overlay"
    )(request())
    assert seen == ["/from/env"]
    assert os.environ["ONEX_WORKSPACE_CONFIG_ROOT"] == "/from/env"


def test_no_root_declared_leaves_the_environment_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ONEX_WORKSPACE_CONFIG_ROOT", raising=False)
    seen = patch_env_reading_opener(monkeypatch, SeamCaller(terminal()))
    bus_ticket_call(bus_lane=LANE, timeout_s=TIMEOUT_S)(request())
    assert seen == [None]


@pytest.mark.parametrize("wrong", ["parent_envelope_id", "correlation_id", "payload"])
def test_ticket_call_ignores_crossed_reply_before_matching_reply(
    monkeypatch: pytest.MonkeyPatch, wrong: str
) -> None:
    """A stale parent or correlation cannot win the race against the real reply."""
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    receive = AsyncMock()

    async def subscribe(topic: str, callback: object) -> AsyncMock:
        if topic == TOPICS.success:
            receive.side_effect = callback
        return AsyncMock()

    async def publish(topic: str, key: bytes, value: bytes) -> None:
        assert topic == TOPICS.command
        command = json.loads(value)
        identity = command["correlation_id"]
        body = {"correlation_id": identity, "source": "current"}
        valid = {
            "parent_envelope_id": command["envelope_id"],
            "correlation_id": identity,
            "payload": body,
        }
        stale = {**valid, "payload": {**body, "source": "stale"}}
        if wrong == "payload":
            stale["payload"]["correlation_id"] = str(uuid4())
        else:
            stale[wrong] = str(uuid4())
        for row in (stale, valid):
            await receive(SimpleNamespace(value=json.dumps(row).encode()))

    handle = SimpleNamespace(
        publish=publish, subscribe=AsyncMock(), subscribe_ungrouped=subscribe
    )

    @contextlib.asynccontextmanager
    async def opener(
        *, bus: str, lane: str, kafka_bootstrap: str | None, workspace: Path | None
    ) -> AsyncIterator[object]:
        yield handle

    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    reply = bus_ticket_call(bus_lane=LANE, timeout_s=TIMEOUT_S)(request())
    assert reply.payload["source"] == "current"
