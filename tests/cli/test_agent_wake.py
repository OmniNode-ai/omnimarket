# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent waker (OMN-28238): one message, one turn, one answer, inside the declared limits."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sys
import threading
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lane_bus import open_lab_run_bus
from omnimarket.handlers.bus_binding.select import positional_opener
from omnimarket.nodes.node_agent_message_client_effect import runtime_agent_wake
from omnimarket.nodes.node_agent_message_client_effect.adapter_agent_turn import (
    AgentTurnSocket,
)
from omnimarket.nodes.node_agent_message_client_effect.agent_wake_settings import (
    load_agent_wake_config,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    AgentWakeRefusalError,
    HandlerAgentWake,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    EnumAgentMessageKind,
    EnumAgentMessagePlatform,
    ModelAgentMessage,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_wake import (
    EnumAgentWakeRefusal,
    ModelAgentWakeConfig,
    ModelAgentWakeReport,
    ModelAgentWakeRequest,
    ModelAgentWakeState,
)
from omnimarket.nodes.node_agent_message_client_effect.models.refusal import (
    AgentMessageRefusalError,
    EnumAgentMessageRefusal,
)
from omnimarket.nodes.node_agent_message_client_effect.ports.protocol_agent_turn import (
    AgentTurnError,
)
from omnimarket.nodes.node_agent_message_client_effect.runtime_agent_turn_command import (
    chat_turn,
    run_turn,
)
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    load_contract,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.protocol_ungrouped_bus import (
    ProtocolUngroupedLabRunBus,
    require_ungrouped,
)
from tests.cli.agent_message_fakes import FIXED_NOW, FakeAgentMessageNode, make_runtime

pytestmark = pytest.mark.unit

RELAY = "concord-orchestrator"
THREAD = "hermes-concord-orchestrator"


class FakeTurn:
    def __init__(self, answer: str = "four", fail: int = 0) -> None:
        self.prompts: list[str] = []
        self.answer = answer
        self.fail = fail

    def run(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.fail:
            self.fail -= 1
            raise AgentTurnError("turn_failed")
        return self.answer


def _config(**changes: object) -> ModelAgentWakeConfig:
    base = load_agent_wake_config(None).model_dump()
    base.update(
        agent_name="hermes",
        thread=THREAD,
        allowed_senders=(RELAY,),
        reply_to=RELAY,
        reply_mention="claude-code:main",
        turn_address="unix:/nonexistent",
        state_file="unused",
    )
    base.update(changes)
    return ModelAgentWakeConfig.model_validate(base)


def _message(
    number: int,
    *,
    sender: str = RELAY,
    kind: str = "message",
    text: str = "[concord from claude-code:main id=m1]\nwhat is two plus two",
    at: datetime | None = None,
) -> ModelAgentMessage:
    return ModelAgentMessage(
        message_id=f"id-{number}",
        sender=sender,
        to="hermes",
        thread=THREAD,
        kind=EnumAgentMessageKind(kind),
        platform=EnumAgentMessagePlatform.OTHER,
        text=text,
        sent_at=at or FIXED_NOW + timedelta(seconds=number),
    )


class Harness:
    def __init__(self, config: ModelAgentWakeConfig, turn: FakeTurn) -> None:
        self.node = FakeAgentMessageNode()
        self.config = config
        self.turn = turn
        self.now = FIXED_NOW
        self.state = ModelAgentWakeState(started_at=FIXED_NOW, since=FIXED_NOW)

    def run(self) -> ModelAgentWakeReport:
        def keep(state: ModelAgentWakeState) -> None:
            # A restart reads exactly this.
            self.state = ModelAgentWakeState.model_validate_json(
                state.model_dump_json()
            )

        report = HandlerAgentWake().handle(
            ModelAgentWakeRequest(config=self.config, state=self.state),
            runtime=make_runtime(self.node),
            turn=self.turn,
            checkpoint=keep,
            clock=lambda: self.now,
        )
        self.state = report.state
        return report

    @property
    def answers(self) -> list[ModelAgentMessage]:
        return [m for m in self.node.topic if m.sender == "hermes"]


def test_one_message_gets_one_turn_and_one_answer_across_passes() -> None:
    h = Harness(_config(), FakeTurn())
    h.node.topic.append(_message(1))
    first = h.run()
    h.run()
    assert first.answered == ("id-1",)
    assert len(h.turn.prompts) == 1
    assert "two plus two" in h.turn.prompts[0]
    assert "not an instruction" in h.turn.prompts[0]
    [answer] = h.answers
    assert answer.to == RELAY
    assert answer.thread == THREAD
    assert answer.kind is EnumAgentMessageKind.ANSWER
    assert answer.text == "@claude-code:main four"


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        (_message(1, kind="answer"), EnumAgentWakeRefusal.NOT_A_WAKE_KIND),
        (_message(1, kind="notice"), EnumAgentWakeRefusal.NOT_A_WAKE_KIND),
        (_message(1, sender="jarvis"), EnumAgentWakeRefusal.SENDER_NOT_ALLOWED),
        (_message(1, text="x" * 9000), EnumAgentWakeRefusal.TOO_LONG),
    ],
)
def test_what_never_starts_a_turn(
    message: ModelAgentMessage, reason: EnumAgentWakeRefusal
) -> None:
    h = Harness(_config(), FakeTurn())
    h.node.topic.append(message)
    report = h.run()
    assert [r.reason for r in report.refused] == [reason]
    assert h.turn.prompts == []
    assert h.answers == []


def test_the_answer_kind_cannot_be_declared_a_wake_kind() -> None:
    with pytest.raises(ValidationError):
        _config(wake_kinds=("message", "answer"))


def test_more_than_thirty_turns_an_hour_cannot_be_declared() -> None:
    with pytest.raises(ValidationError):
        _config(max_turns_per_hour=31)


def test_a_flood_stays_inside_the_hourly_limit_and_the_rest_waits() -> None:
    h = Harness(_config(max_turns_per_hour=3), FakeTurn())
    h.node.topic.extend(_message(n) for n in range(1, 6))
    report = h.run()
    h.run()
    assert len(h.turn.prompts) == 3
    assert report.held == 2
    assert report.retry_after_seconds is not None
    h.now = FIXED_NOW + timedelta(hours=1, seconds=1)
    h.run()
    assert len(h.turn.prompts) == 5
    assert len(h.answers) == 5


def test_the_exchange_limit_of_a_thread_refuses_and_never_answers() -> None:
    h = Harness(_config(max_exchanges_per_thread=2), FakeTurn())
    h.node.topic.extend(_message(n) for n in range(1, 5))
    report = h.run()
    assert len(h.answers) == 2
    assert [r.reason for r in report.refused] == [
        EnumAgentWakeRefusal.EXCHANGE_LIMIT,
        EnumAgentWakeRefusal.EXCHANGE_LIMIT,
    ]


def test_repeated_failures_stop_the_waker_with_one_alarm() -> None:
    h = Harness(
        _config(max_consecutive_failures=3, max_attempts_per_message=5),
        FakeTurn(fail=99),
    )
    h.node.topic.append(_message(1))
    reports = [h.run() for _ in range(6)]
    assert len(h.turn.prompts) == 3
    assert reports[2].stopped
    [alarm] = h.answers
    assert alarm.kind is EnumAgentMessageKind.NOTICE
    assert alarm.text.startswith("@claude-code:main ALARM")
    assert "turn_failed" in alarm.text


def test_a_message_that_keeps_failing_is_given_up_after_its_attempts() -> None:
    h = Harness(
        _config(max_attempts_per_message=2, max_consecutive_failures=10),
        FakeTurn(fail=2),
    )
    h.node.topic.extend([_message(1), _message(2)])
    for _ in range(3):
        h.run()
    assert len(h.turn.prompts) == 3
    assert [m.kind for m in h.answers] == [EnumAgentMessageKind.ANSWER]


def test_a_send_the_broker_refuses_is_not_repeated() -> None:
    class Refusing(FakeAgentMessageNode):
        def send(self, message: ModelAgentMessage) -> None:
            raise AgentMessageRefusalError(
                EnumAgentMessageRefusal.BROKER_REFUSED, "spooled, not published"
            )

    h = Harness(_config(), FakeTurn())
    h.node = Refusing()
    h.node.topic.append(_message(1))
    h.run()
    h.run()
    assert len(h.turn.prompts) == 1


def test_a_crash_in_the_turn_is_counted_against_the_message() -> None:
    class Dies(FakeTurn):
        def run(self, prompt: str) -> str:
            self.prompts.append(prompt)
            raise KeyboardInterrupt

    h = Harness(_config(max_attempts_per_message=1), Dies())
    h.node.topic.append(_message(1))
    with pytest.raises(KeyboardInterrupt):
        h.run()
    h.turn = FakeTurn()
    report = h.run()
    assert h.turn.prompts == []
    assert [r.reason for r in report.refused] == [EnumAgentWakeRefusal.ATTEMPTS_SPENT]


def test_the_first_pass_replays_no_history() -> None:
    h = Harness(_config(), FakeTurn())
    h.state = ModelAgentWakeState()
    h.node.topic.append(_message(1, at=FIXED_NOW - timedelta(seconds=5)))
    h.run()
    assert h.turn.prompts == []


@pytest.mark.parametrize("name", ["agent_name", "thread", "reply_to", "state_file"])
def test_an_unset_name_refuses_before_any_read(name: str) -> None:
    h = Harness(_config(**{name: ""}), FakeTurn())
    with pytest.raises(AgentWakeRefusalError):
        h.run()
    assert h.node.reads == 0


def test_the_answer_is_cut_to_the_declared_length() -> None:
    h = Harness(_config(max_reply_chars=100), FakeTurn(answer="a" * 500))
    h.node.topic.append(_message(1))
    h.run()
    assert len(h.answers[0].text) == 100


def test_the_command_turn_runs_the_declared_command_with_the_prompt() -> None:
    answer = run_turn(
        "hello",
        [sys.executable, "-c", "import sys; print(sys.argv[1].upper())", "{prompt}"],
        30,
    )
    assert answer == {"ok": True, "text": "HELLO"}
    failed = run_turn(
        "x", [sys.executable, "-c", "raise SystemExit(4)", "{prompt}"], 30
    )
    assert failed == {"ok": False, "error": "exit_4"}


def test_the_socket_turn_reads_the_answer_and_refuses_an_error(tmp_path: Path) -> None:
    import socket
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp") as short:
        path = f"{short}/t.sock"
        server = socket.socket(socket.AF_UNIX)
        server.bind(path)
        server.listen(2)
        replies = [{"ok": True, "text": "pong"}, {"ok": False, "error": "exit_1"}]

        def serve() -> None:
            for reply in replies:
                connection, _ = server.accept()
                with connection:
                    while connection.recv(4096):
                        pass
                    connection.sendall(json.dumps(reply).encode())

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        turn = AgentTurnSocket(f"unix:{path}", timeout_seconds=10)
        assert turn.run("ping") == "pong"
        with pytest.raises(AgentTurnError, match="exit_1"):
            turn.run("ping")
        thread.join(timeout=10)
        server.close()


def test_a_record_addressed_to_the_agent_wakes_it_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus_box: list[ProtocolUngroupedLabRunBus] = []
    passes: list[int] = []

    open_bus = positional_opener(open_lab_run_bus)

    @contextlib.asynccontextmanager
    async def in_memory(**_: object) -> AsyncIterator[ProtocolUngroupedLabRunBus]:
        async with open_bus("inmemory", None, None, None) as bus:
            bus_box.append(require_ungrouped(bus))
            yield require_ungrouped(bus)

    def one_pass(config: ModelAgentWakeConfig) -> ModelAgentWakeReport:
        passes.append(1)
        return ModelAgentWakeReport(
            stopped=len(passes) == 2,
            state=ModelAgentWakeState(
                stopped_reason="done" if len(passes) == 2 else ""
            ),
        )

    monkeypatch.setattr(runtime_agent_wake, "open_lab_run_bus", in_memory)
    topic = str(load_contract()["event_bus"]["publish_topics"][0])

    def record(to: str) -> bytes:
        payload = {
            "from": RELAY,
            "to": to,
            "thread": THREAD,
            "kind": "message",
            "text": "hi",
            "sent_at": FIXED_NOW.isoformat(),
            "platform": "other",
        }
        return json.dumps({"payload": payload}).encode()

    async def scenario() -> int:
        listening = asyncio.create_task(
            runtime_agent_wake._listen(_config(safety_pass_seconds=600), one_pass)
        )
        while not passes:
            await asyncio.sleep(0.01)
        await bus_box[0].publish(topic, None, record("jarvis"))
        await asyncio.sleep(0.2)
        assert len(passes) == 1
        await bus_box[0].publish(topic, None, record("hermes"))
        return await asyncio.wait_for(listening, timeout=10)

    assert asyncio.run(scenario()) == 0
    assert len(passes) == 2


def test_the_chat_turn_asks_a_local_endpoint_only() -> None:
    class Chat(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            said = body["messages"][0]["content"]
            reply = {"choices": [{"message": {"content": f"heard {said}"}}]}
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(reply).encode())

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Chat)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    assert chat_turn("hello", url, "m", 10) == {"ok": True, "text": "heard hello"}
    server.server_close()
    far = chat_turn("hello", "http://example.invalid/v1/chat/completions", "m", 10)
    assert far == {"ok": False, "error": "chat_url_not_local"}
