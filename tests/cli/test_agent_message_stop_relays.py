# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Both relays across a stop of agent messages (OMN-28236): nothing is lost and nothing is carried twice.

Each relay runs its own handler, the client's bus path and the real agent message node; the room, Concord, the topic
and the sender directory are fakes. The failure modes:

- a pass during a stop moves the saved position, so what waited is never carried;
- a stop that lands in the middle of a pass leaves a message already sent unsaved, so it is sent again as a new one.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

import pytest

from omnimarket.nodes.node_agent_message_client_effect.adapter_bus_node import (
    agent_message_node_factory,
    open_bus_node,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_hub_relay import (
    HandlerAgentHubRelay,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_concord_relay import (
    HandlerConcordRelay,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRelayState,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message_request import (
    ModelAgentMessageReadRequest,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_concord_relay import (
    ModelConcordRelayRequest,
    ModelConcordRelayState,
)
from omnimarket.nodes.node_agent_message_client_effect.models.refusal import (
    AgentMessageRefusalError,
)
from omnimarket.nodes.node_agent_message_client_effect.runtime import (
    AgentMessageRuntime,
    BusSettings,
)
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from tests.cli import test_agent_concord_relay as concord_case
from tests.cli import test_agent_hub_relay as hub_case
from tests.cli.agent_message_fakes import FIXED_NOW
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
)
from tests.unit.nodes.node_agent_message_effect.conftest import FakeBus, message_fields

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.agent-message.v1"


class _Bus(FakeBus):
    """The fake topic, with something that happens after each publish."""

    def __init__(self) -> None:
        super().__init__()
        self.after_publish: Callable[[], None] = lambda: None

    def publish(
        self,
        topic: str,
        payload: object,
        *,
        key: str | None = None,
        correlation_id: str | None = None,
        content_event_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        super().publish(topic, payload, key=key, correlation_id=correlation_id)
        self.after_publish()


class _Lane:
    """The topic, the switch, a clock that moves between passes, and the relay's saved state."""

    relay: str
    peer: str
    thread: str
    address = ""

    def __init__(self, spool: Path) -> None:
        self.bus = _Bus()
        self.directory = FakeAgentDirectory()
        self.now: datetime = FIXED_NOW
        handler = HandlerAgentMessage(
            emitter=HandlerEventEmitEffect(publish_adapter=self.bus, spool_dir=spool),
            bus=self.bus,
            registry=self.directory,
            login_principal=lambda: None,
        )
        self.runtime = AgentMessageRuntime(
            open_node=partial(
                open_bus_node,
                BusSettings(bus="inmemory"),
                agent_message_node_factory(lambda: handler),
            ),
            environ={},
            clock=lambda: self.now,
        )
        self.saved = ""

    def stop(self) -> None:
        self.directory.stopped = "stopped by a test"

    def start(self) -> None:
        self.directory.stopped = None

    def peer_says(self, word: str) -> None:
        wire = message_fields(
            **{
                "from": self.peer,
                "to": self.relay,
                "thread": self.thread,
                "text": f"{self.address}{word}",
                "sent_at": self.now.isoformat(),
            }
        )
        self.bus.publish(TOPIC, wire)

    def peer_has(self) -> list[str]:
        """The last word of each message the peer's own read returns."""
        result = self.runtime.read(
            ModelAgentMessageReadRequest(to=self.peer, thread=self.thread)
        )
        return [m.text.split()[-1] for m in result.messages]

    def step(self) -> None:
        self.now += timedelta(minutes=1)
        self.run()

    def refused_step(self) -> None:
        with pytest.raises(AgentMessageRefusalError) as refused:
            self.step()
        assert refused.value.code.value == "messaging_stopped"

    def run(self) -> None:
        raise NotImplementedError

    def say(self, word: str) -> None:
        raise NotImplementedError

    def delivered(self) -> list[str]:
        raise NotImplementedError


class _HubLane(_Lane):
    relay, peer, thread = hub_case.RELAY, hub_case.PEER, hub_case.CONFIG.thread

    def __init__(self, spool: Path) -> None:
        super().__init__(spool)
        self.room = hub_case.FakeRoom()
        self.saved = ModelAgentHubRelayState().model_dump_json()

    def _save(self, state: ModelAgentHubRelayState) -> None:
        self.saved = state.model_dump_json()

    def run(self) -> None:
        HandlerAgentHubRelay(
            self.room, self.runtime, clock=lambda: self.now, checkpoint=self._save
        ).relay_once(
            hub_case.CONFIG, ModelAgentHubRelayState.model_validate_json(self.saved)
        )

    def say(self, word: str) -> None:
        self.room.say("claude", f"@onex-bus {word}")

    def delivered(self) -> list[str]:
        return [
            m.body.split()[-1] for m in self.room.messages if m.sender == "onex-bus"
        ]


class _ConcordLane(_Lane):
    relay, peer, thread = concord_case.RELAY, concord_case.PEER, concord_case.THREAD
    address = f"@{concord_case.SESSION} "

    def __init__(self, spool: Path) -> None:
        super().__init__(spool)
        self.concord = concord_case.FakeConcord()
        self.saved = ModelConcordRelayState().model_dump_json()

    def _save(self, state: ModelConcordRelayState) -> None:
        self.saved = state.model_dump_json()

    def run(self) -> None:
        report = HandlerConcordRelay().handle(
            ModelConcordRelayRequest(
                config=concord_case._config(),
                state=ModelConcordRelayState.model_validate_json(self.saved),
            ),
            inbox=self.concord,
            runtime=self.runtime,
            checkpoint=self._save,
            clock=lambda: self.now,
        )
        self._save(report.state)

    def say(self, word: str) -> None:
        self.concord.say(concord_case.SESSION, word)

    def delivered(self) -> list[str]:
        return [content.split()[-1] for _to, content in self.concord.posted]


@pytest.fixture(params=[_HubLane, _ConcordLane], ids=["agent-hub", "concord"])
def lane(request: pytest.FixtureRequest, tmp_path: Path) -> _Lane:
    made: _Lane = request.param(tmp_path / "spool")
    made.step()
    return made


def test_what_waited_during_a_stop_is_carried_once_after_the_start(
    lane: _Lane,
) -> None:
    lane.peer_says("in-1")
    lane.say("out-1")
    lane.stop()
    before, records = lane.saved, len(lane.bus.records)
    lane.refused_step()
    lane.say("out-2")
    lane.refused_step()
    assert lane.saved == before
    assert len(lane.bus.records) == records
    assert lane.delivered() == []

    lane.start()
    lane.step()
    lane.step()
    assert lane.peer_has() == ["out-1", "out-2"]
    assert lane.delivered() == ["in-1"]


@pytest.mark.parametrize("sent_before_the_stop", [1, 2])
def test_a_stop_in_the_middle_of_a_pass_sends_nothing_twice(
    lane: _Lane, sent_before_the_stop: int
) -> None:
    lane.peer_says("in-1")
    lane.say("out-1")
    lane.say("out-2")
    last = len(lane.bus.records) + sent_before_the_stop

    def stop_after() -> None:
        if len(lane.bus.records) == last:
            lane.stop()

    lane.bus.after_publish = stop_after
    lane.refused_step()
    assert len(lane.bus.records) == last
    lane.bus.after_publish = lambda: None

    lane.start()
    lane.step()
    lane.step()
    assert lane.peer_has() == ["out-1", "out-2"]
    assert lane.delivered() == ["in-1"]
