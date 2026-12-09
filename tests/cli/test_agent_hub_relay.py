# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Agent Hub relay pilot (OMN-26583) against a fake room and a fake topic."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.nodes.node_agent_message_client_effect.adapter_agent_hub_room import (
    loopback_base_url,
)
from omnimarket.nodes.node_agent_message_client_effect.cli import agent_message_group
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_hub_relay import (
    AgentHubRelayRefusalError,
    HandlerAgentHubRelay,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRelayConfig,
    ModelAgentHubRelayState,
    ModelAgentHubRoomMessage,
    ModelAgentHubRoomPage,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    EnumAgentMessageKind,
    EnumAgentMessagePlatform,
    ModelAgentMessage,
)
from tests.cli.agent_message_fakes import FIXED_NOW, FakeAgentMessageNode, make_runtime

pytestmark = pytest.mark.unit

RELAY = "relay-h053"
PEER = "peer-h051"
CONFIG = ModelAgentHubRelayConfig(bus_sender=RELAY, bus_to=PEER, thread="hub-t1")


class FakeRoom:
    def __init__(self) -> None:
        self.messages: list[ModelAgentHubRoomMessage] = []

    def say(self, sender: str, body: str) -> int:
        seq = len(self.messages) + 1
        self.messages.append(
            ModelAgentHubRoomMessage(
                seq=seq, channel="general", sender=sender, body=body
            )
        )
        return seq

    def read_after(self, channel: str, since_seq: int | None) -> ModelAgentHubRoomPage:
        after = since_seq or 0
        return ModelAgentHubRoomPage(
            latest_seq=len(self.messages),
            messages=tuple(
                m for m in self.messages if m.channel == channel and m.seq > after
            ),
        )

    def post(self, channel: str, sender: str, body: str) -> int:
        assert channel == "general"
        return self.say(sender, body)


def _peer_message(
    text: str, message_id: str, *, sender: str = PEER
) -> ModelAgentMessage:
    return ModelAgentMessage(
        message_id=message_id,
        sender=sender,
        to=RELAY,
        thread="hub-t1",
        kind=EnumAgentMessageKind.MESSAGE,
        platform=EnumAgentMessagePlatform.CLAUDE,
        text=text,
        sent_at=FIXED_NOW + timedelta(seconds=5),
    )


def _relay() -> tuple[FakeRoom, FakeAgentMessageNode, HandlerAgentHubRelay]:
    room, node = FakeRoom(), FakeAgentMessageNode()
    return (
        room,
        node,
        HandlerAgentHubRelay(room, make_runtime(node), clock=lambda: FIXED_NOW),
    )


def test_first_pass_starts_at_latest_and_relays_no_history() -> None:
    room, node, relay = _relay()
    room.say("claude", "@onex-bus old history")
    report = relay.relay_once(CONFIG, ModelAgentHubRelayState())
    assert report.room_to_bus == ()
    assert report.bus_to_room == ()
    assert report.state.room_seq == 1
    assert report.state.bus_since == FIXED_NOW
    assert node.topic == []


def test_room_mention_goes_to_topic_as_the_relay_sender_only() -> None:
    room, node, relay = _relay()
    state = relay.relay_once(CONFIG, ModelAgentHubRelayState()).state
    room.say("claude", "no mention here")
    room.say("codex", "@onex-bus hello bus from the room")
    room.say("claude", "@onex-busy is another handle")
    report = relay.relay_once(CONFIG, state)
    assert len(report.room_to_bus) == 1
    [sent] = node.topic
    assert sent.sender == RELAY
    assert sent.to == PEER
    assert sent.thread == "hub-t1"
    assert (
        sent.text
        == "[agent-hub #general @codex seq=2] @onex-bus hello bus from the room"
    )
    assert report.state.room_seq == 3
    again = relay.relay_once(CONFIG, report.state)
    assert again.room_to_bus == ()
    assert len(node.topic) == 1


def test_peer_topic_message_is_posted_once_and_others_stay_in_topic() -> None:
    room, node, relay = _relay()
    state = relay.relay_once(CONFIG, ModelAgentHubRelayState()).state
    node.topic.append(_peer_message("@claude hello room from the bus", "evt-peer-1"))
    node.topic.append(_peer_message("not a peer", "evt-other-1", sender="stranger"))
    report = relay.relay_once(CONFIG, state)
    assert report.bus_to_room == (1,)
    assert report.skipped_senders == ("stranger",)
    [posted] = room.messages
    assert posted.sender == "onex-bus"
    assert (
        posted.body
        == "[onex bus from=peer-h051 id=evt-peer-1] @claude hello room from the bus"
    )
    again = relay.relay_once(CONFIG, report.state)
    assert again.bus_to_room == ()
    assert len(room.messages) == 1
    assert again.room_to_bus == ()


def test_relay_never_sends_its_own_room_posts_back() -> None:
    _room, node, relay = _relay()
    state = relay.relay_once(CONFIG, ModelAgentHubRelayState()).state
    node.topic.append(_peer_message("ask @onex-bus to echo", "evt-peer-2"))
    state = relay.relay_once(CONFIG, state).state
    report = relay.relay_once(CONFIG, state)
    assert report.room_to_bus == ()
    assert [m.sender for m in node.topic] == [PEER]


@pytest.mark.parametrize(
    ("update", "needle"),
    [
        ({"bus_to": ""}, "--bus-to"),
        ({"thread": " "}, "--thread"),
        ({"relay_handle": "Bad Handle"}, "not a room handle"),
        ({"bus_sender": ""}, "relay sender is unset"),
    ],
)
def test_bad_settings_are_refused_before_any_read(
    update: dict[str, str], needle: str
) -> None:
    _room, node, relay = _relay()
    with pytest.raises(AgentHubRelayRefusalError, match=needle):
        relay.relay_once(CONFIG.model_copy(update=update), ModelAgentHubRelayState())
    assert node.reads == 0
    assert node.sends == 0


@pytest.mark.parametrize(
    "url",
    [
        "http://203.0.113.5:18790",
        "https://127.0.0.1:18790",
        "http://example.com",
        "http://127.0.0.1:18790/x",
    ],
)
def test_only_a_loopback_hub_is_accepted(url: str) -> None:
    with pytest.raises(AgentHubRelayRefusalError, match="loopback"):
        loopback_base_url(url)


def test_loopback_hub_urls_are_accepted() -> None:
    assert loopback_base_url("http://127.0.0.1:18790/") == "http://127.0.0.1:18790"
    assert loopback_base_url("http://localhost:18790") == "http://localhost:18790"


def test_command_refuses_a_remote_hub_with_exit_2(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text("t", encoding="utf-8")
    result = CliRunner().invoke(
        agent_message_group,
        [
            "relay-agent-hub",
            "--hub-url",
            "http://203.0.113.5:18790",
            "--hub-token-file",
            str(token),
            "--bus-to",
            PEER,
            "--thread",
            "hub-t1",
            "--state-file",
            str(tmp_path / "state.json"),
        ],
        obj=make_runtime(FakeAgentMessageNode(), {"ONEX_LANE": RELAY}),
    )
    assert result.exit_code == 2
    assert "loopback" in result.output
    assert not (tmp_path / "state.json").exists()


_RELAY_MODULE = (
    "omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_hub_relay"
)


def test_contract_binds_the_relay_without_routing_it_at_boot() -> None:
    """The relay is bound by its in-process entrypoint, never by a routed operation.

    The relay's room and runtime are not boot-injectable, so a handler_routing entry would
    quarantine it at runtime boot; the contract still binds it so the file shape gate holds.
    """
    import omnimarket.nodes.node_agent_message_client_effect as node_pkg

    contract = yaml.safe_load(
        (Path(node_pkg.__file__).parent / "contract.yaml").read_text()
    )
    routed = [
        entry["handler"]["module"]
        for entry in contract["handler_routing"]["handlers"] or []
    ]
    assert _RELAY_MODULE not in routed
    assert contract["in_process_entrypoint"]["handler"]["module"] == _RELAY_MODULE
    assert (
        contract["in_process_entrypoint"]["handler"]["name"] == "HandlerAgentHubRelay"
    )
