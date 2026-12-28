# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A message sent through Concord is answered in Concord with no person starting a turn (OMN-28238, AC3).

In the repository: the real relay, waker, turn socket adapter and the turn unit's own command line, against a
fake Concord store, a fake topic and a fake chat endpoint. The turn socket is served as systemd serves it, one
process per connection with the socket as its standard input and output. It does not read the running hosts.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import tempfile
import threading
from importlib import resources
from pathlib import Path

import pytest

from omnimarket.nodes.node_agent_message_client_effect.adapter_agent_turn import (
    AgentTurnSocket,
)
from omnimarket.nodes.node_agent_message_client_effect.agent_wake_settings import (
    load_agent_wake_config,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    HandlerAgentWake,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_wake import (
    ModelAgentWakeConfig,
    ModelAgentWakeRequest,
    ModelAgentWakeState,
)
from tests.cli.agent_chat_fakes import serving_chat
from tests.cli.agent_message_fakes import FIXED_NOW, make_runtime
from tests.cli.test_agent_concord_relay import RELAY, SESSION, THREAD, Relay

pytestmark = pytest.mark.unit

AGENT_NAME = "hermes"
QUESTION = "what is two plus two"


def unit_command(turn: list[str]) -> list[str]:
    """The turn unit's ExecStart with this interpreter and the given turn in place of its placeholders."""
    unit = (
        resources.files("omnimarket.nodes.node_agent_message_client_effect")
        .joinpath("agent_wake_units", "onex-agent-turn@.service")
        .read_text(encoding="utf-8")
    )
    [line] = [x for x in unit.splitlines() if x.startswith("ExecStart=")]
    words = line.removeprefix("ExecStart=").split()
    assert words[-1] == "@TURN@"
    return [sys.executable, *words[1:-1], *turn]


def answered_in_concord(turn: list[str], workdir: Path) -> list[tuple[str, str]]:
    """Send one message through Concord and run the relay and the waker; what Concord was then sent."""
    relay = Relay(bus_recipient=AGENT_NAME)
    relay.node.signing_senders = frozenset({RELAY})
    relay.run()
    with tempfile.TemporaryDirectory(dir="/tmp") as short:
        path = f"{short}/turn.sock"
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(path)
            server.listen(1)

            def serve() -> None:
                connection, _ = server.accept()
                with connection:
                    subprocess.run(
                        unit_command(turn),
                        stdin=connection.fileno(),
                        stdout=connection.fileno(),
                        env={"HOME": str(workdir), "PATH": "/usr/bin:/bin"},
                        cwd=workdir,
                        timeout=90,
                        check=False,
                    )

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            config = ModelAgentWakeConfig.model_validate(
                load_agent_wake_config(None).model_dump()
                | {
                    "agent_name": AGENT_NAME,
                    "thread": THREAD,
                    "allowed_senders": (RELAY,),
                    "reply_to": RELAY,
                    "reply_mention": SESSION,
                    "turn_address": f"unix:{path}",
                    "state_file": "unused",
                }
            )
            relay.concord.say(SESSION, QUESTION)
            relay.run()
            report = HandlerAgentWake().handle(
                ModelAgentWakeRequest(
                    config=config,
                    state=ModelAgentWakeState(started_at=FIXED_NOW, since=FIXED_NOW),
                ),
                runtime=make_runtime(relay.node),
                turn=AgentTurnSocket(config.turn_address, timeout_seconds=100),
                checkpoint=lambda _: None,
                clock=lambda: FIXED_NOW,
            )
            thread.join(timeout=100)
    assert report.failed == ()
    relay.run()
    return relay.concord.posted


def test_a_concord_message_is_answered_in_concord_by_a_command_turn(
    tmp_path: Path,
) -> None:
    reads = "import sys; print('four' if sys.argv[1].count('two plus two') else 'lost')"
    [(to, content)] = answered_in_concord(
        ["--", sys.executable, "-c", reads, "{prompt}"], tmp_path
    )
    assert to == SESSION
    assert "four" in content


def test_a_concord_message_is_answered_in_concord_by_a_chat_turn(
    tmp_path: Path,
) -> None:
    with serving_chat("local-model") as chat:
        [(to, content)] = answered_in_concord(
            ["--chat-url", chat.url, "--chat-model", "local-model"], tmp_path
        )
    assert to == SESSION
    assert "heard" in content
    [body] = chat.asked
    assert QUESTION in body["messages"][-1]["content"]
