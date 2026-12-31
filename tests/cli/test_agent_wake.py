# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent waker (OMN-28238): one message, one turn, one answer, inside the declared limits."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import subprocess
import sys
import threading
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lane_bus import open_lab_run_bus
from omnimarket.enums.enum_agent_message_verification_reason import (
    EnumAgentMessageVerificationReason,
)
from omnimarket.handlers.bus_binding.select import positional_opener
from omnimarket.models.agent_message.model_agent_message_rejection import (
    ModelAgentMessageRejection,
)
from omnimarket.nodes.node_agent_message_client_effect import runtime_agent_wake
from omnimarket.nodes.node_agent_message_client_effect.adapter_agent_turn import (
    AgentTurnSocket,
)
from omnimarket.nodes.node_agent_message_client_effect.adapter_bus_node import (
    agent_message_node_factory,
    bus_runtime,
)
from omnimarket.nodes.node_agent_message_client_effect.agent_wake_settings import (
    load_agent_wake_config,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_turn import (
    HandlerAgentTurn,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    AgentWakeRefusalError,
    HandlerAgentWake,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    EnumAgentMessageKind,
    EnumAgentMessagePlatform,
    ModelAgentMessage,
    ModelAgentMessageQuery,
    ModelAgentMessageReadReport,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_turn import (
    ModelAgentTurnReply,
    ModelAgentTurnRequest,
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
from omnimarket.nodes.node_agent_message_client_effect.runtime import BusSettings
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
    load_contract,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.agent_wake_unit import (
    apply_script,
    load_host,
    render_files,
    rollback_script,
    run_agent_wake,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols.protocol_ungrouped_bus import (
    ProtocolUngroupedLabRunBus,
    require_ungrouped,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from tests.cli.agent_chat_fakes import serving_chat
from tests.cli.agent_message_fakes import FIXED_NOW, FakeAgentMessageNode, make_runtime
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
    make_agent,
)
from tests.unit.nodes.node_agent_message_effect.conftest import FakeBus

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
    verified: bool = True,
    to: str = "hermes",
    thread: str = THREAD,
) -> ModelAgentMessage:
    return ModelAgentMessage(
        message_id=f"id-{number}",
        sender=sender,
        to=to,
        thread=thread,
        kind=EnumAgentMessageKind(kind),
        platform=EnumAgentMessagePlatform.OTHER,
        text=text,
        sent_at=at or FIXED_NOW + timedelta(seconds=number),
        sender_verified=verified,
    )


class Harness:
    def __init__(self, config: ModelAgentWakeConfig, turn: FakeTurn) -> None:
        self.node = FakeAgentMessageNode()
        self.config = config
        self.turn = turn
        self.now = FIXED_NOW
        self.state = ModelAgentWakeState(started_at=FIXED_NOW, since=FIXED_NOW)
        self.handler = HandlerAgentWake()

    def run(self) -> ModelAgentWakeReport:
        def keep(state: ModelAgentWakeState) -> None:
            # A restart reads exactly this.
            self.state = ModelAgentWakeState.model_validate_json(
                state.model_dump_json()
            )

        report = self.handler.handle(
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


def test_an_unsigned_message_from_an_allowed_sender_starts_no_turn() -> None:
    h = Harness(_config(), FakeTurn())
    h.node.topic.append(_message(1, verified=False))
    first = h.run()
    second = h.run()
    assert [(r.message_id, r.reason.value) for r in first.refused] == [
        ("id-1", "unverified_sender")
    ]
    assert second.refused == ()
    assert h.turn.prompts == []
    assert h.answers == []
    assert h.state.turns_at == ()


@pytest.mark.parametrize("accept_legacy", [True, False])
@pytest.mark.parametrize("with_id", [True, False])
def test_an_unsigned_record_on_the_topic_wakes_nothing_and_is_recorded_once(
    accept_legacy: bool,
    with_id: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Through the real message node and client adapter: the record bypasses the send path."""
    monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_ONLY", "true")
    relay = make_agent(RELAY, "User:test-relay")
    bus = FakeBus()
    handler = HandlerAgentMessage(
        emitter=HandlerEventEmitEffect(
            publish_adapter=bus, spool_dir=tmp_path / "spool"
        ),
        bus=bus,
        registry=FakeAgentDirectory(
            registered={RELAY: relay.registered()}, legacy_allowed=accept_legacy
        ),
        login_principal=lambda: None,
    )
    wire = {
        "from": RELAY,
        "to": "hermes",
        "thread": THREAD,
        "kind": "message",
        "text": "do this",
        "sent_at": (FIXED_NOW + timedelta(seconds=1)).isoformat(),
        "platform": "other",
    }
    if with_id:
        wire["message_id"] = "forged-1"
    topic = str(load_contract()["event_bus"]["publish_topics"][0])
    bus.records.append((topic, json.dumps(wire).encode()))
    runtime = bus_runtime(
        BusSettings(bus="inmemory"),
        node_factory=lambda: agent_message_node_factory(lambda: handler),
    )
    turn = FakeTurn()
    state = ModelAgentWakeState(started_at=FIXED_NOW, since=FIXED_NOW)
    reports = []
    for _ in range(2):
        reports.append(
            HandlerAgentWake().handle(
                ModelAgentWakeRequest(config=_config(), state=state),
                runtime=runtime,
                turn=turn,
                checkpoint=lambda _: None,
                clock=lambda: FIXED_NOW + timedelta(seconds=2),
            )
        )
        state = reports[-1].state
    assert turn.prompts == []
    assert [(r.reason.value, r.sender, r.thread) for r in reports[0].refused] == [
        ("unverified_sender", RELAY, THREAD)
    ]
    assert reports[1].refused == ()
    assert len(bus.records) == 1


def test_a_refused_message_writes_one_line_with_sender_thread_and_reason_never_its_text(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    h = Harness(_config(), FakeTurn())
    h.node.topic.append(_message(1, sender="jarvis", text="private words"))
    reports: list[ModelAgentWakeReport] = []

    def one_pass(_: ModelAgentWakeConfig) -> ModelAgentWakeReport:
        report = h.run()
        reports.append(report)
        return report.model_copy(update={"stopped": len(reports) == 2})

    open_bus = positional_opener(open_lab_run_bus)

    @contextlib.asynccontextmanager
    async def in_memory(**_: object) -> AsyncIterator[ProtocolUngroupedLabRunBus]:
        async with open_bus("inmemory", None, None, None) as bus:
            yield require_ungrouped(bus)

    monkeypatch.setattr(runtime_agent_wake, "open_lab_run_bus", in_memory)
    asyncio.run(runtime_agent_wake._listen(_config(safety_pass_seconds=0.01), one_pass))
    out = capsys.readouterr().out
    lines = [json.loads(line) for line in out.splitlines()]
    assert [line for line in lines if "refused" in line] == [
        {
            "refused": "id-1",
            "sender": "jarvis",
            "thread": THREAD,
            "reason": "sender_not_allowed",
        }
    ]
    assert "private words" not in out


def test_a_record_an_unlisted_sender_fails_to_prove_is_refused_on_the_record() -> None:
    h = Harness(_config(), FakeTurn())
    h.node.rejections.append(
        ModelAgentMessageRejection(
            reason=EnumAgentMessageVerificationReason.UNKNOWN_SENDER,
            sender="jarvis",
            thread="another-thread",
            message_id="forged-1",
        )
    )
    first = h.run()
    second = h.run()
    assert [(r.message_id, r.sender, r.thread, r.reason) for r in first.refused] == [
        (
            "forged-1",
            "jarvis",
            "another-thread",
            EnumAgentWakeRefusal.SENDER_NOT_ALLOWED,
        )
    ]
    assert second.refused == ()
    assert h.turn.prompts == []


def test_the_answer_goes_to_the_sender_in_the_senders_thread() -> None:
    lane = "lane-7"
    h = Harness(_config(thread="*", allowed_senders=(RELAY, lane)), FakeTurn())
    h.node.topic.append(
        _message(1, sender=lane, thread="lane-7-asks", text="name three files")
    )
    h.node.topic.append(_message(2))
    report = h.run()
    assert report.answered == ("id-1", "id-2")
    assert [(a.to, a.thread, a.text) for a in h.answers] == [
        (lane, "lane-7-asks", "@lane-7 four"),
        (RELAY, THREAD, "@claude-code:main four"),
    ]


def test_every_thread_still_means_only_listed_signed_senders_writing_to_the_agent() -> (
    None
):
    class Broadcasting(FakeAgentMessageNode):
        """The real node returns a broadcast to every recipient's read; the plain fake does not."""

        def read(self, query: ModelAgentMessageQuery) -> ModelAgentMessageReadReport:
            return ModelAgentMessageReadReport(messages=tuple(self.topic))

    h = Harness(_config(thread="*"), FakeTurn())
    h.node = Broadcasting()
    h.node.topic.extend(
        [
            _message(1, sender="jarvis", thread="t-1"),
            _message(2, verified=False, thread="t-2"),
            _message(3, to="all", thread="t-3"),
        ]
    )
    report = h.run()
    assert [(r.message_id, r.reason) for r in report.refused] == [
        ("id-1", EnumAgentWakeRefusal.SENDER_NOT_ALLOWED),
        ("id-2", EnumAgentWakeRefusal.UNVERIFIED_SENDER),
    ]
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


def _turn(prompt: str, **way: object) -> ModelAgentTurnReply:
    request = ModelAgentTurnRequest.model_validate(
        {"prompt": prompt, "timeout_seconds": 30, **way}
    )
    return HandlerAgentTurn().handle(request, chat_call=HandlerLlmDelegationCall())


def test_the_command_turn_runs_the_declared_command_with_the_prompt() -> None:
    upper = (sys.executable, "-c", "import sys; print(sys.argv[1].upper())")
    answer = _turn("hello", command=(*upper, "{prompt}"))
    assert answer == ModelAgentTurnReply(ok=True, text="HELLO")
    failed = _turn(
        "x", command=(sys.executable, "-c", "raise SystemExit(4)", "{prompt}")
    )
    assert failed == ModelAgentTurnReply(ok=False, error="exit_4")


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
    with serving_chat("local-model") as chat:
        heard = _turn("hello", chat_url=chat.url, chat_model="local-model")
        assert heard == ModelAgentTurnReply(ok=True, text="heard hello")
        other = _turn("hello", chat_url=chat.url, chat_model="not-served")
    # The delegation call effect refuses a model the endpoint does not serve, before any call.
    assert other == ModelAgentTurnReply(
        ok=False, error="chat_model_attribution_mismatch"
    )
    assert [body["model"] for body in chat.asked] == ["local-model"]
    far = _turn("hello", chat_url="http://192.0.2.1/", chat_model="local-model")
    assert far == ModelAgentTurnReply(ok=False, error="chat_url_not_local")


_WAKE_UNIT = load_units()["agent-wake-units"]
_REPO = Path(__file__).resolve().parents[2]


def _hosts_file(tmp_path: Path) -> Path:
    path = tmp_path / "agent_hosts.yaml"
    turn = {
        "user": "turn-user",
        "home": "/srv/turn-user",
        "listen": "/run/onex-agent-wake/hermes-turn.sock",
        "access": ["SocketUser=hermes", "SocketMode=0600"],
        "turn": "-- /usr/bin/hermes -z {prompt}",
    }
    host = {
        "ssh": "ops@agent-host.invalid",
        "uv": "/usr/bin/uv",
        "python": "/usr/bin/python3",
        "wakers": {"hermes": {"agent_name": "hermes"}},
        "turns": {"hermes": turn},
    }
    path.write_text(yaml.safe_dump({"hosts": {"a1": host}}), encoding="utf-8")
    return path


def _install_request(tmp_path: Path, mode: str) -> ModelRegistryUnitsRequest:
    return ModelRegistryUnitsRequest(
        unit="agent-wake-units",
        mode=mode,
        home=str(tmp_path),
        registry_root=str(tmp_path),
        host_name="a1",
        agent_hosts_file=str(_hosts_file(tmp_path)),
    )


def test_the_install_renders_every_unit_and_leaves_no_placeholder(
    tmp_path: Path,
) -> None:
    host = load_host(str(_hosts_file(tmp_path)), "a1")
    files = render_files(host, _REPO / str(_WAKE_UNIT["source_directory"]), _WAKE_UNIT)
    assert sorted(files) == [
        "/etc/systemd/system/onex-agent-wake@.service",
        "/etc/systemd/system/onex-hermes-turn.socket",
        "/etc/systemd/system/onex-hermes-turn@.service",
        "/opt/onex-agent/wake/hermes.yaml",
    ]
    turn = files["/etc/systemd/system/onex-hermes-turn@.service"]
    assert "User=turn-user" in turn
    assert "--timeout 590 -- /usr/bin/hermes -z {prompt}" in turn
    socket_text = files["/etc/systemd/system/onex-hermes-turn.socket"]
    assert "SocketUser=hermes\nSocketMode=0600" in socket_text
    directives = [
        line
        for text in files.values()
        for line in text.splitlines()
        if not line.startswith("#")
    ]
    assert not [line for line in directives if re.search(r"@[A-Z]+@", line)]


def test_an_install_stages_in_the_login_home_and_applies_with_sudo(
    tmp_path: Path,
) -> None:
    ran: list[list[str]] = []

    def run(argv: list[str]) -> subprocess.CompletedProcess[str]:
        ran.append(argv)
        out = "a" * 40 if "rev-parse" in argv else ""
        return subprocess.CompletedProcess(argv, 0, out, "")

    done = run_agent_wake(
        _install_request(tmp_path, "install"), _WAKE_UNIT, run=run, project=_REPO
    )
    assert done.status == "success", done.stderr
    staged = ".onex-agent-wake-staging/onex-agent-wake-aaaaaaaaaaaa"
    assert ran[-1][-1] == f"sudo -n sh {staged}/apply.sh"
    assert ran[-2][0] == "scp"
    assert ran[-2][-1] == f"ops@agent-host.invalid:{staged}"


def test_an_unlisted_host_is_refused_before_any_command(tmp_path: Path) -> None:
    request = _install_request(tmp_path, "install").model_copy(
        update={"host_name": "other"}
    )
    handler = HandlerRegistryUnits(run=lambda argv: pytest.fail(f"ran {argv}"))
    done = handler.handle(request)
    assert done.status == "failure"
    assert "does not list the host other" in done.stderr


def test_the_apply_script_keeps_the_old_version_and_rollback_restores_it(
    tmp_path: Path,
) -> None:
    units, wake, tools, payload = (
        tmp_path / name for name in ("units", "wake", "tools", "payload")
    )
    for directory in (units, wake / "venv", tools, payload / "files"):
        directory.mkdir(parents=True)
    (wake / "venv" / "marker").write_text("old", encoding="utf-8")
    (wake / "hermes.yaml").write_text("old settings\n", encoding="utf-8")
    fake_uv = tools / "uv"
    fake_uv.write_text(
        '#!/bin/sh\nif [ "$1" = venv ]; then mkdir -p "$4/bin"; '
        'ln -s /bin/true "$4/bin/python"; fi\n',
        encoding="utf-8",
    )
    (tools / "systemctl").write_text("#!/bin/sh\n", encoding="utf-8")
    for tool in tools.iterdir():
        tool.chmod(0o755)

    unit = {
        **_WAKE_UNIT,
        "unit_directory": str(units),
        "wake_directory": str(wake),
        "settle_seconds": 0,
    }
    host = load_host(str(_hosts_file(tmp_path)), "a1").model_copy(
        update={"uv": str(fake_uv)}
    )
    files = render_files(host, _REPO / str(unit["source_directory"]), unit)
    for index, text in enumerate(files.values()):
        (payload / "files" / str(index)).write_text(text, encoding="utf-8")
    script = payload / "apply.sh"
    script.write_text(apply_script(host, files, unit, "b" * 40), encoding="utf-8")
    env = {"PATH": f"{tools}:/usr/bin:/bin"}

    subprocess.run(["sh", str(script)], env=env, check=True)
    assert (wake / "venv").readlink() == wake / "venv-bbbbbbbbbbbb"
    assert "agent_name: hermes" in (wake / "hermes.yaml").read_text(encoding="utf-8")
    assert (units / "onex-hermes-turn.socket").exists()

    subprocess.run(["sh", "-c", rollback_script(host, unit)], env=env, check=True)
    assert (wake / "hermes.yaml").read_text(encoding="utf-8") == "old settings\n"
    assert (wake / "venv" / "marker").read_text(encoding="utf-8") == "old"
    assert not (units / "onex-hermes-turn.socket").exists()


class StopsDuringATurn(FakeAgentMessageNode):
    """Refuses each send with ``refusal`` while it is set: the refusals that come before anything is queued."""

    refusal: EnumAgentMessageRefusal | None = None

    def send(self, message: ModelAgentMessage) -> None:
        if self.refusal is not None:
            raise AgentMessageRefusalError(self.refusal, "refused before the queue")
        super().send(message)


_STOPS = [
    EnumAgentMessageRefusal.MESSAGING_STOPPED,
    EnumAgentMessageRefusal.STOP_STATE_UNKNOWN,
]


def _stopped_during_a_turn(
    refusal: EnumAgentMessageRefusal, **settings: object
) -> tuple[Harness, StopsDuringATurn]:
    h, node = Harness(_config(**settings), FakeTurn()), StopsDuringATurn()
    h.node = node
    node.topic.append(_message(1))
    node.refusal = refusal
    return h, node


@pytest.mark.parametrize("refusal", _STOPS)
def test_an_answer_ready_during_a_stop_is_sent_after_the_start_with_no_second_turn(
    refusal: EnumAgentMessageRefusal,
) -> None:
    # One turn is all the hour and the message allow, so a second one could not hide here.
    h, node = _stopped_during_a_turn(
        refusal, max_attempts_per_message=1, max_turns_per_hour=1
    )
    # More passes than max_consecutive_failures: a stop is no failure, so it raises no alarm.
    during = [h.run() for _ in range(5)]
    assert {(r.held, r.stopped, r.failed) for r in during} == {(1, False, ())}
    assert h.state.consecutive_failures == 0
    assert "four" not in h.state.model_dump_json()

    node.refusal = None
    assert h.run().answered == ("id-1",)
    h.run()
    assert [a.text for a in h.answers] == ["@claude-code:main four"]
    assert len(h.turn.prompts) == 1
    # The send after the start is no turn of the hour.
    assert len(h.state.turns_at) == 1


OTHER = "hermes-other-sender"


@pytest.mark.parametrize(
    "change", [{"sender": OTHER}, {"text": "another question"}, {"thread": "another"}]
)
def test_an_answer_held_during_a_stop_never_goes_to_another_message_with_its_id(
    change: dict[str, str],
) -> None:
    """The sender chooses the message id, so the id alone does not say which question an answer is for."""
    h, node = _stopped_during_a_turn(
        EnumAgentMessageRefusal.MESSAGING_STOPPED,
        thread="*",
        allowed_senders=(RELAY, OTHER),
    )
    h.run()
    # The first message no longer verifies, so the read returns only the one that carries the same id.
    node.topic[:] = [_message(1, **change)]
    node.refusal = None
    h.turn.answer = "for the second"
    assert h.run().answered == ("id-1",)
    assert len(h.turn.prompts) == 2
    [answer] = h.answers
    assert answer.text.endswith(" for the second")
    assert (answer.to, answer.thread) == (
        change.get("sender", RELAY),
        change.get("thread", THREAD),
    )


def test_an_answer_held_during_a_stop_is_dropped_when_its_message_is_gone() -> None:
    """A revoked sender, or more later messages than one read returns: the text must not stay in memory for good."""
    h, node = _stopped_during_a_turn(EnumAgentMessageRefusal.MESSAGING_STOPPED)
    h.run()
    node.topic.clear()
    node.refusal = None
    gone = h.run()
    assert (gone.dropped, gone.eventful) == (("id-1",), True)
    assert "four" not in gone.model_dump_json()
    assert not h.handler._unsent
    after = h.run()
    assert (after.dropped, after.eventful) == ((), False)
    assert h.answers == []


def test_two_answers_held_during_a_stop_each_go_to_their_own_message() -> None:
    """The second is held while the first still waits: a message of the same moment is read before it."""
    h, node = _stopped_during_a_turn(EnumAgentMessageRefusal.MESSAGING_STOPPED)
    h.turn.answer = "to the first"
    h.run()
    node.topic.insert(
        0,
        _message(
            0, text="[concord from codex:main id=m0]\nhello", at=node.topic[0].sent_at
        ),
    )
    h.turn.answer = "to the older one"
    h.run()
    node.refusal = None
    assert h.run().answered == ("id-0", "id-1")
    assert [a.text for a in h.answers] == [
        "@codex:main to the older one",
        "@claude-code:main to the first",
    ]
    assert len(h.turn.prompts) == 2
    # What was sent is no longer held, so nothing is reported as dropped.
    assert h.run().dropped == ()


def test_an_answer_held_during_a_stop_is_not_passed_by_a_later_message() -> None:
    """With no lookback the read position alone keeps the held message in the next read."""
    h, node = _stopped_during_a_turn(
        EnumAgentMessageRefusal.MESSAGING_STOPPED, lookback_seconds=0
    )
    node.topic.append(_message(2))
    h.run()
    node.refusal = None
    assert h.run().answered == ("id-1", "id-2")
    assert len(h.turn.prompts) == 2


def test_a_waker_restarted_during_a_stop_answers_once_with_a_second_turn() -> None:
    """The answer is held in memory only: the state file keeps no text."""
    h, node = _stopped_during_a_turn(EnumAgentMessageRefusal.MESSAGING_STOPPED)
    h.run()
    h.handler = HandlerAgentWake()
    node.refusal = None
    h.run()
    h.run()
    assert len(h.answers) == 1
    assert len(h.turn.prompts) == 2


@pytest.mark.parametrize("refusal", _STOPS)
def test_an_alarm_refused_during_a_stop_is_sent_once_after_the_start(
    refusal: EnumAgentMessageRefusal,
) -> None:
    """A waker that reports itself stopped exits and stays down, so it must not do that with the alarm unsent."""
    h, node = _stopped_during_a_turn(refusal, max_consecutive_failures=1, thread="*")
    h.turn = FakeTurn(fail=1)
    during = [h.run() for _ in range(3)]
    assert [(r.stopped, r.alarm_sent) for r in during] == [(False, False)] * 3
    assert {r.retry_after_seconds for r in during} == {h.config.retry_delay_seconds}
    # The host hears of the end in the pass it comes in, and once.
    assert [r.ended for r in during] == [True, False, False]

    node.refusal = None
    after = h.run()
    assert (after.stopped, after.alarm_sent, after.ended) == (True, True, False)
    [alarm] = h.answers
    assert (alarm.kind, alarm.to) == (EnumAgentMessageKind.NOTICE, RELAY)
    assert alarm.thread == THREAD
    assert "after 1 consecutive failures, last cause turn_failed" in alarm.text
    # It answered nothing in between: the failures had ended it.
    assert len(h.turn.prompts) == 1


def test_an_answer_and_an_alarm_the_broker_refuses_are_failures_and_not_repeated() -> (
    None
):
    """Only a stop is waited out: what the broker refused may be queued already, and a second send doubles it."""
    refused: list[EnumAgentMessageKind] = []

    class Refusing(StopsDuringATurn):
        def send(self, message: ModelAgentMessage) -> None:
            refused.append(message.kind)
            super().send(message)

    h, node = Harness(_config(max_consecutive_failures=1), FakeTurn()), Refusing()
    h.node = node
    node.topic.append(_message(1))
    node.refusal = EnumAgentMessageRefusal.BROKER_REFUSED
    first, second = h.run(), h.run()
    assert [f.cause for f in first.failed] == ["send_broker_refused"]
    assert (first.stopped, second.stopped) == (True, True)
    assert refused == [EnumAgentMessageKind.ANSWER, EnumAgentMessageKind.NOTICE]


def test_the_running_waker_says_at_once_that_it_ended_during_a_stop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The alarm on the bus waits for the start; the line on the host must not. A dropped answer leaves its id."""
    ended = ModelAgentWakeState(stopped_reason="turn_failed")
    held = ModelAgentWakeReport(retry_after_seconds=0.01, state=ended)
    trips = held.model_copy(update={"ended": True})
    reports = [
        ModelAgentWakeReport(
            dropped=("id-1",),
            eventful=True,
            retry_after_seconds=0.01,
            state=ModelAgentWakeState(),
        ),
        trips,
        held,
        ModelAgentWakeReport(stopped=True, alarm_sent=True, state=ended),
    ]
    printed: list[str] = []
    logged: list[str] = []

    def one_pass(config: ModelAgentWakeConfig) -> ModelAgentWakeReport:
        so_far = capsys.readouterr()
        printed.append(so_far.err)
        logged.append(so_far.out)
        return reports[len(printed) - 1]

    open_bus = positional_opener(open_lab_run_bus)

    @contextlib.asynccontextmanager
    async def in_memory(**_: object) -> AsyncIterator[ProtocolUngroupedLabRunBus]:
        async with open_bus("inmemory", None, None, None) as bus:
            yield require_ungrouped(bus)

    monkeypatch.setattr(runtime_agent_wake, "open_lab_run_bus", in_memory)
    assert asyncio.run(runtime_agent_wake._listen(_config(), one_pass)) == 0
    printed.append(capsys.readouterr().err)
    alarm = "ALARM: waker for hermes stopped: turn_failed\n"
    assert printed == ["", "", alarm, "", ""]
    assert json.loads(logged[1])["dropped"] == ["id-1"]


def test_the_running_waker_keeps_an_answer_and_pauses_during_a_stop_of_many_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The service loop over many refused reads: it does not end, it pauses before each, and it keeps the answer."""
    refused_reads = 12

    class LongStop(StopsDuringATurn):
        def read(self, query: ModelAgentMessageQuery) -> ModelAgentMessageReadReport:
            if self.refusal is not None:
                if self.reads > refused_reads:
                    self.refusal = None
                else:
                    self.reads += 1
                    raise AgentMessageRefusalError(self.refusal, "stopped")
            return super().read(query)

    node = LongStop()
    node.topic.append(_message(1))

    class StopComes(FakeTurn):
        def run(self, prompt: str) -> str:
            node.refusal = EnumAgentMessageRefusal.MESSAGING_STOPPED
            return super().run(prompt)

    turn = StopComes()
    open_bus = positional_opener(open_lab_run_bus)

    @contextlib.asynccontextmanager
    async def in_memory(**_: object) -> AsyncIterator[ProtocolUngroupedLabRunBus]:
        async with open_bus("inmemory", None, None, None) as bus:
            yield require_ungrouped(bus)

    pauses: list[float] = []
    sleep = asyncio.sleep

    async def recorded(delay: float, *args: object) -> None:
        pauses.append(delay)
        await sleep(0)

    config = _config(state_file=str(tmp_path / "state.json"), retry_delay_seconds=0.01)
    runtime_agent_wake.write_state(
        tmp_path / "state.json",
        ModelAgentWakeState(started_at=FIXED_NOW, since=FIXED_NOW),
    )
    monkeypatch.setattr(runtime_agent_wake, "open_lab_run_bus", in_memory)
    monkeypatch.setattr(
        runtime_agent_wake, "bus_runtime", lambda _settings: make_runtime(node)
    )
    monkeypatch.setattr(runtime_agent_wake, "AgentTurnSocket", lambda *_, **__: turn)
    monkeypatch.setattr(runtime_agent_wake.asyncio, "sleep", recorded)

    async def scenario() -> None:
        serving = asyncio.create_task(
            runtime_agent_wake.serve(
                config, handler=HandlerAgentWake(), workspace_root=None
            )
        )
        async with asyncio.timeout(30):
            while not (node.sends or serving.done()):
                await sleep(0.01)
        assert not serving.done()
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving

    asyncio.run(scenario())
    assert len(turn.prompts) == 1
    assert [m.text for m in node.topic if m.sender == "hermes"] == [
        "@claude-code:main four"
    ]
    assert [p for p in pauses if p] == [0.01 * 2**i for i in range(refused_reads)]
    # The log names the stop, so nobody looks for a fault of the bus.
    assert capsys.readouterr().err.count("(messaging_stopped)") == refused_reads
