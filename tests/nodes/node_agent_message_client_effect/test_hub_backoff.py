# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Agent Hub relay waits out an unreachable loopback hub instead of ending with exit 1 (OMN-27631)."""

from __future__ import annotations

import errno
import json
import urllib.error
from datetime import timedelta
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_agent_message_client_effect import (
    adapter_agent_hub_room,
    cli,
)
from omnimarket.nodes.node_agent_message_client_effect.cli import agent_message_group
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_hub_relay import (
    BACKOFF_CAP_SECONDS,
    hub_unreachable,
    next_backoff,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_hub_relay import (
    ModelAgentHubRelayState,
    ModelAgentHubRoomMessage,
    ModelAgentHubRoomPage,
)
from tests.cli.agent_message_fakes import FIXED_NOW, FakeAgentMessageNode, make_runtime

pytestmark = pytest.mark.unit

RELAY = "relay-lane"
FIXTURE = Path(__file__).parent / "fixtures" / "recorded_unreachable_hub.json"


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(
        ConnectionRefusedError(errno.ECONNREFUSED, "Connection refused")
    )


class FlakyRoom:
    """A room that refuses connections for its first ``refusals`` calls, then answers."""

    def __init__(self, refusals: int) -> None:
        self.refusals = refusals
        self.attempts = 0
        self.messages: list[ModelAgentHubRoomMessage] = []

    def read_after(self, channel: str, since_seq: int | None) -> ModelAgentHubRoomPage:
        self.attempts += 1
        if self.attempts <= self.refusals:
            raise refused()
        after = since_seq or 0
        return ModelAgentHubRoomPage(
            latest_seq=len(self.messages),
            messages=tuple(m for m in self.messages if m.seq > after),
        )

    def post(self, channel: str, sender: str, body: str) -> int:
        raise AssertionError("no bus message to post in these tests")


def run_relay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    room: FlakyRoom,
    node: FakeAgentMessageNode,
    *,
    passes: int,
    interval: str = "5",
) -> tuple[object, list[float]]:
    sleeps: list[float] = []
    monkeypatch.setattr(cli.time, "sleep", sleeps.append)
    monkeypatch.setattr(
        adapter_agent_hub_room, "AgentHubRoomHttp", lambda _url, _token: room
    )
    token = tmp_path / "token"
    token.write_text("t", encoding="utf-8")
    result = CliRunner().invoke(
        agent_message_group,
        [
            "relay-agent-hub",
            "--hub-url",
            "http://127.0.0.1:18790",
            "--hub-token-file",
            str(token),
            "--bus-to",
            "peer-lane",
            "--thread",
            "hub-t1",
            "--state-file",
            str(tmp_path / "state.json"),
            "--interval",
            interval,
            "--passes",
            str(passes),
        ],
        obj=make_runtime(node, {"ONEX_LANE": RELAY}),
    )
    return result, sleeps


def test_hub_unreachable_backoff_grows_to_a_cap_and_never_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    room = FlakyRoom(refusals=12)
    result, sleeps = run_relay(
        monkeypatch, tmp_path, room, FakeAgentMessageNode(), passes=1
    )
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert sleeps[:7] == [5, 10, 20, 40, 80, 160, 300]
    assert set(sleeps[6:]) == {BACKOFF_CAP_SECONDS}
    assert len(sleeps) == 12
    assert "waiting: hub unreachable" in result.output  # type: ignore[attr-defined]


def test_hub_unreachable_backoff_covers_only_an_unreachable_hub() -> None:
    assert hub_unreachable(refused())
    assert hub_unreachable(ConnectionResetError())
    assert hub_unreachable(TimeoutError())
    assert not hub_unreachable(
        urllib.error.HTTPError("http://127.0.0.1", 401, "no", {}, None)  # type: ignore[arg-type]
    )
    assert not hub_unreachable(ValueError("x"))
    assert next_backoff(0, 5, 300) == 5
    assert next_backoff(200, 5, 300) == 300


def test_hub_returns_after_backoff_resumes_from_the_cursor_without_loss_or_repeat(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    room = FlakyRoom(refusals=3)
    room.messages = [
        ModelAgentHubRoomMessage(seq=1, channel="general", sender="x", body="old"),
        ModelAgentHubRoomMessage(
            seq=2, channel="general", sender="codex", body="@onex-bus ping"
        ),
    ]
    (tmp_path / "state.json").write_text(
        ModelAgentHubRelayState(
            room_seq=1, bus_since=FIXED_NOW - timedelta(seconds=1)
        ).model_dump_json(),
        encoding="utf-8",
    )
    node = FakeAgentMessageNode()
    result, sleeps = run_relay(monkeypatch, tmp_path, room, node, passes=2)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert sleeps[:3] == [5, 10, 20]
    assert len(node.topic) == 1
    assert node.topic[0].text.endswith("@onex-bus ping")
    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert saved["room_seq"] == 2


def test_recorded_unreachable_hub_no_longer_ends_with_exit_1(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert recorded["recorded_exit_code"] == 1
    refusals = 47
    room = FlakyRoom(refusals=refusals)
    result, sleeps = run_relay(
        monkeypatch,
        tmp_path,
        room,
        FakeAgentMessageNode(),
        passes=1,
        interval=recorded["command"][recorded["command"].index("--interval") + 1],
    )
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    assert len(sleeps) == refusals
    assert max(sleeps) == BACKOFF_CAP_SECONDS


def test_a_single_pass_still_reports_an_unreachable_hub_as_a_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result, sleeps = run_relay(
        monkeypatch,
        tmp_path,
        FlakyRoom(refusals=1),
        FakeAgentMessageNode(),
        passes=1,
        interval="0",
    )
    assert result.exit_code != 0  # type: ignore[attr-defined]
    assert sleeps == []
