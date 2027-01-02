# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Agent Hub relay pilot (OMN-26583) against a fake room and a fake topic."""

from __future__ import annotations

import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_agent_message_client_effect import adapter_agent_hub_room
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


def _urlopen_lines_without_boundary_tag(source: str) -> list[int]:
    """Lines calling urlopen whose own line lacks the guard's per-line boundary tag."""
    return [
        number
        for number, line in enumerate(source.splitlines(), start=1)
        if "urllib.request.urlopen(" in line and "# no-contract-check:" not in line
    ]


def test_hub_urlopen_carries_the_imperative_guard_boundary_tag() -> None:
    adapter = Path(adapter_agent_hub_room.__file__).read_text(encoding="utf-8")
    assert "urllib.request.urlopen(" in adapter
    assert _urlopen_lines_without_boundary_tag(adapter) == []


def test_untagged_urlopen_is_reported() -> None:
    untagged = "with urllib.request.urlopen(request, timeout=1) as r:\n    pass\n"
    assert _urlopen_lines_without_boundary_tag(untagged) == [1]


class _TimedRelay:
    """The relay with a clock the test moves and the state each pass leaves for the next."""

    def __init__(self) -> None:
        self.room, self.node = FakeRoom(), FakeAgentMessageNode()
        self.now: datetime = FIXED_NOW
        self.relay = HandlerAgentHubRelay(
            self.room, make_runtime(self.node), clock=lambda: self.now
        )
        self.state = ModelAgentHubRelayState()

    def hear(self, message_id: str, at: timedelta, *, sender: str = PEER) -> None:
        self.node.topic.append(
            _peer_message(f"body {message_id}", message_id, sender=sender).model_copy(
                update={"sent_at": FIXED_NOW + at}
            )
        )

    def run_at(self, offset: timedelta) -> None:
        self.now = FIXED_NOW + offset
        self.state = self.relay.relay_once(CONFIG, self.state).state

    def posted(self) -> list[str]:
        return [m.body.rsplit(" ", 1)[1] for m in self.room.messages]


@pytest.mark.parametrize(
    ("sender", "ahead"),
    [("stranger", timedelta(days=365)), (PEER, timedelta(hours=12))],
)
def test_a_message_dated_ahead_does_not_hide_the_next_one(
    sender: str, ahead: timedelta
) -> None:
    relay = _TimedRelay()
    relay.run_at(timedelta())
    relay.hear("evt-odd", ahead, sender=sender)
    relay.run_at(timedelta(minutes=3))
    # Sent between two passes, so bringing the position back to the clock alone would miss it.
    relay.hear("evt-next", timedelta(hours=4))
    relay.run_at(timedelta(hours=5))
    relay.run_at(timedelta(hours=5, minutes=5))
    expected = ["evt-odd", "evt-next"] if sender == PEER else ["evt-next"]
    assert relay.posted() == expected


def test_a_saved_position_dated_ahead_comes_back_to_the_clock() -> None:
    relay = _TimedRelay()
    relay.run_at(timedelta())
    relay.state = relay.state.model_copy(
        update={"bus_since": FIXED_NOW + timedelta(days=365)}
    )
    relay.run_at(timedelta(hours=1))
    assert relay.state.bus_since is not None
    assert relay.state.bus_since <= relay.now
    relay.hear("evt-next", timedelta(hours=2))
    relay.run_at(timedelta(hours=2))
    assert relay.posted() == ["evt-next"]


def test_the_command_keeps_a_position_brought_back_when_the_hub_is_down(
    tmp_path: Path,
) -> None:
    token, state_file = tmp_path / "token", tmp_path / "state.json"
    token.write_text("t", encoding="utf-8")
    ahead = datetime.now(UTC) + timedelta(days=365)
    state_file.write_text(
        ModelAgentHubRelayState(
            room_seq=3, bus_since=ahead, relayed_bus_ids=("evt-1",)
        ).model_dump_json(),
        encoding="utf-8",
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        closed_port = probe.getsockname()[1]
    result = CliRunner().invoke(
        agent_message_group,
        [
            "relay-agent-hub",
            "--hub-url",
            f"http://127.0.0.1:{closed_port}",
            "--hub-token-file",
            str(token),
            "--bus-to",
            PEER,
            "--thread",
            "hub-t1",
            "--state-file",
            str(state_file),
        ],
        obj=make_runtime(FakeAgentMessageNode(), {"ONEX_LANE": RELAY}),
    )
    assert isinstance(result.exception, OSError)
    kept = ModelAgentHubRelayState.model_validate_json(state_file.read_text("utf-8"))
    assert kept.bus_since is not None
    assert kept.bus_since <= datetime.now(UTC)
    assert (kept.room_seq, kept.relayed_bus_ids) == (3, ("evt-1",))


def test_a_late_message_is_carried_while_one_dated_ahead_is_in_the_topic() -> None:
    relay = _TimedRelay()
    relay.run_at(timedelta())
    relay.hear("evt-odd", timedelta(hours=12))
    relay.run_at(timedelta(minutes=3))
    relay.hear("evt-late", timedelta(minutes=2, seconds=58))
    relay.run_at(timedelta(minutes=4))
    assert relay.posted() == ["evt-odd", "evt-late"]


def test_a_message_dated_ahead_is_posted_once_past_the_kept_ids() -> None:
    relay = _TimedRelay()
    relay.run_at(timedelta())
    relay.hear("evt-odd", timedelta(hours=12))
    relay.run_at(timedelta(minutes=1))
    names = [f"evt-{n:04d}" for n in range(600)]
    for start in range(0, len(names), 100):
        minute = 2 + start // 100
        for n, name in enumerate(names[start : start + 100]):
            relay.hear(name, timedelta(minutes=minute, milliseconds=n))
        relay.run_at(timedelta(minutes=minute, seconds=30))
    relay.run_at(timedelta(hours=12, minutes=1))
    relay.run_at(timedelta(hours=12, minutes=2))
    assert relay.posted() == ["evt-odd", *names]


def _step_back_once(
    relay: _TimedRelay, monkeypatch: pytest.MonkeyPatch, when: str, to: timedelta
) -> None:
    """Move the clock once in the next pass: while the room is read, or while the topic is read."""
    owner: object = relay.room if when == "room is read" else relay.node
    name = "read_after" if when == "room is read" else "read"
    real = getattr(owner, name)

    def step(*args: object) -> object:
        relay.now = FIXED_NOW + to
        monkeypatch.setattr(owner, name, real)
        return real(*args)

    monkeypatch.setattr(owner, name, step)


@pytest.mark.parametrize("when", ["room is read", "topic is read"])
def test_a_clock_that_steps_back_in_a_pass_hides_no_later_message(
    monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    relay = _TimedRelay()
    relay.run_at(timedelta())
    relay.hear("evt-1", timedelta(seconds=20))
    _step_back_once(relay, monkeypatch, when, timedelta(seconds=-1))
    relay.run_at(timedelta(seconds=21))
    assert relay.state.bus_since is not None
    assert relay.state.bus_since <= relay.now
    relay.hear("evt-next", timedelta(seconds=-1))
    relay.run_at(timedelta(seconds=30))
    relay.run_at(timedelta(seconds=60))
    assert relay.posted() == ["evt-1", "evt-next"]


def test_a_message_sent_after_the_clock_steps_back_goes_out_in_the_same_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = _TimedRelay()
    relay.run_at(timedelta())
    _step_back_once(relay, monkeypatch, "room is read", timedelta(seconds=-1))
    relay.hear("evt-next", timedelta(seconds=-1))
    # The clock recovers while the topic is read, so only the check before the read sees the step.
    _step_back_once(relay, monkeypatch, "topic is read", timedelta(seconds=1))
    relay.run_at(timedelta(seconds=1))
    assert relay.posted() == ["evt-next"]
    relay.run_at(timedelta(seconds=30))
    assert relay.posted() == ["evt-next"]


@pytest.mark.parametrize("when", ["room is read", "topic is read"])
@pytest.mark.parametrize("starts", [True, False], ids=["first pass", "later pass"])
def test_a_clock_that_steps_back_past_the_start_posts_no_older_message(
    monkeypatch: pytest.MonkeyPatch, when: str, starts: bool
) -> None:
    relay = _TimedRelay()
    relay.hear("evt-before-start", timedelta(minutes=-30))
    if not starts:
        relay.run_at(timedelta())
    _step_back_once(relay, monkeypatch, when, timedelta(hours=-1))
    relay.run_at(timedelta(seconds=30))
    relay.hear("evt-next", timedelta(minutes=-59))
    # The clock recovers before the next pass.
    relay.run_at(timedelta(minutes=1))
    relay.run_at(timedelta(minutes=2))
    assert relay.posted() == ["evt-next"]


def _kept_relay() -> tuple[_TimedRelay, list[ModelAgentHubRelayState]]:
    """A relay whose saved states are listed, as a restart finds them."""
    relay, kept = _TimedRelay(), []
    relay.relay = HandlerAgentHubRelay(
        relay.room,
        make_runtime(relay.node),
        clock=lambda: relay.now,
        checkpoint=kept.append,
    )
    return relay, kept


@pytest.mark.parametrize("second_read", ["answers", "fails"])
def test_a_clock_that_steps_back_while_posting_hides_and_repeats_nothing(
    monkeypatch: pytest.MonkeyPatch, second_read: str
) -> None:
    relay, kept = _kept_relay()
    relay.hear("evt-before-start", timedelta(minutes=-30))
    relay.run_at(timedelta())
    relay.hear("evt-1", timedelta(seconds=20))
    post, read = relay.room.post, relay.node.read

    def fail(*_: object) -> None:
        raise OSError("the topic is down")

    def step(channel: str, sender: str, body: str) -> int:
        relay.now = FIXED_NOW - timedelta(hours=1)
        monkeypatch.setattr(relay.room, "post", post)
        if second_read == "fails":
            monkeypatch.setattr(relay.node, "read", fail)
        return post(channel, sender, body)

    monkeypatch.setattr(relay.room, "post", step)
    if second_read == "fails":
        with pytest.raises(OSError, match="the topic is down"):
            relay.run_at(timedelta(seconds=21))
        monkeypatch.setattr(relay.node, "read", read)
        relay.state = kept[-1]
        relay.run_at(timedelta(minutes=1))
        assert relay.posted() == ["evt-1"]
        return
    relay.run_at(timedelta(seconds=21))
    assert relay.state.bus_since is not None
    assert relay.state.bus_since <= relay.now
    relay.hear("evt-next", timedelta(minutes=-59))
    relay.run_at(timedelta(minutes=1))
    relay.run_at(timedelta(minutes=2))
    assert relay.posted() == ["evt-1", "evt-next"]


@pytest.mark.parametrize("fails", ["first read", "second read"])
def test_a_failed_pass_whose_clock_stepped_back_posts_nothing_twice_or_older(
    monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    relay, kept = _kept_relay()
    relay.hear("evt-before-start", timedelta(minutes=-30))
    relay.run_at(timedelta())
    relay.hear("evt-1", timedelta(seconds=20))
    read = relay.node.read
    calls: list[object] = []

    def step(*args: object) -> object:
        relay.now = FIXED_NOW - timedelta(hours=1)
        calls.append(args)
        if fails == "first read" or len(calls) == 2:
            raise OSError("the topic is down")
        return read(*args)

    monkeypatch.setattr(relay.node, "read", step)
    with pytest.raises(OSError, match="the topic is down"):
        relay.run_at(timedelta(seconds=21))
    monkeypatch.setattr(relay.node, "read", read)
    relay.state = kept[-1]
    relay.run_at(timedelta(minutes=1))
    relay.run_at(timedelta(minutes=2))
    assert relay.posted() == ["evt-1"]


def test_a_clock_that_recovers_while_the_topic_is_read_posts_no_older_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = _TimedRelay()
    relay.hear("evt-before-start", timedelta(minutes=-30))
    relay.run_at(timedelta())
    _step_back_once(relay, monkeypatch, "room is read", timedelta(hours=-2))
    _step_back_once(relay, monkeypatch, "topic is read", timedelta(seconds=2))
    relay.run_at(timedelta(seconds=1))
    relay.run_at(timedelta(minutes=1))
    assert relay.posted() == []


def _timed(relay: _TimedRelay) -> Callable[[float], None]:
    """Let time pass: the clock and the timer move together, and a step moves only the clock."""
    spent = [0.0]
    relay.relay = HandlerAgentHubRelay(
        relay.room,
        make_runtime(relay.node),
        clock=lambda: relay.now,
        timer=lambda: spent[0],
    )

    def wait(seconds: float) -> None:
        relay.now += timedelta(seconds=seconds)
        spent[0] += seconds

    return wait


def _slow_read(
    relay: _TimedRelay,
    monkeypatch: pytest.MonkeyPatch,
    wait: Callable[[float], None],
) -> None:
    """In the next topic read a message is sent after 5 s, and the answer comes 20 s later."""
    read = relay.node.read

    def slow(*args: object) -> object:
        monkeypatch.setattr(relay.node, "read", read)
        wait(5)
        relay.hear("evt-next", relay.now - FIXED_NOW)
        answer = read(*args)
        wait(20)
        return answer

    monkeypatch.setattr(relay.node, "read", slow)


@pytest.mark.parametrize("back", [10, 7200], ids=["less than the read", "far"])
@pytest.mark.parametrize("when", ["before the read", "while posting"])
def test_a_clock_that_steps_back_hides_no_message_sent_during_a_slow_read(
    monkeypatch: pytest.MonkeyPatch, when: str, back: int
) -> None:
    relay = _TimedRelay()
    wait = _timed(relay)
    relay.hear("evt-before-start", timedelta(minutes=-30))
    relay.run_at(timedelta())
    if when == "before the read":
        _step_back_once(relay, monkeypatch, "room is read", timedelta(seconds=-back))
        _slow_read(relay, monkeypatch, wait)
        relay.run_at(timedelta(seconds=1))
        posted = ["evt-next"]
    else:
        relay.hear("evt-1", timedelta(seconds=20))
        post = relay.room.post

        def step(channel: str, sender: str, body: str) -> int:
            relay.now = FIXED_NOW - timedelta(seconds=back)
            monkeypatch.setattr(relay.room, "post", post)
            _slow_read(relay, monkeypatch, wait)
            return post(channel, sender, body)

        monkeypatch.setattr(relay.room, "post", step)
        relay.run_at(timedelta(seconds=21))
        posted = ["evt-1", "evt-next"]
    relay.run_at(timedelta(seconds=60))
    relay.run_at(timedelta(seconds=90))
    assert relay.posted() == posted


def test_a_clock_that_steps_back_and_recovers_in_part_posts_no_older_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relay = _TimedRelay()
    relay.hear("evt-before-start", timedelta(minutes=-30))
    relay.run_at(timedelta())
    _step_back_once(relay, monkeypatch, "room is read", timedelta(hours=-2))
    _step_back_once(relay, monkeypatch, "topic is read", timedelta(minutes=-10))
    relay.run_at(timedelta(seconds=1))
    relay.run_at(timedelta(minutes=1))
    assert relay.posted() == []
