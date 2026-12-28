# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A missing public registration must not let later traffic hide a signed assignment."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.enums.enum_agent_message_verification_reason import (
    EnumAgentMessageVerificationReason as Reason,
)
from omnimarket.models.agent_message.model_agent_message_rejection import (
    ModelAgentMessageRejection,
)
from omnimarket.nodes.node_agent_message_client_effect import runtime_agent_wake
from omnimarket.nodes.node_agent_message_client_effect.adapter_bus_node import (
    agent_message_node_factory,
    bus_runtime,
)
from omnimarket.nodes.node_agent_message_client_effect.handlers.handler_agent_wake import (
    HandlerAgentWake,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message import (
    ModelAgentMessage,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_message_request import (
    ModelAgentMessageReadRequest,
    ModelAgentMessageSendRequest,
)
from omnimarket.nodes.node_agent_message_client_effect.models.model_agent_wake import (
    ModelAgentWakeReport,
    ModelAgentWakeRequest,
    ModelAgentWakeState,
)
from omnimarket.nodes.node_agent_message_client_effect.runtime import BusSettings
from omnimarket.nodes.node_agent_message_effect.handlers.handler_agent_message import (
    HandlerAgentMessage,
)
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from tests.cli.agent_message_fakes import FIXED_NOW
from tests.cli.test_agent_wake import (
    RELAY,
    THREAD,
    FakeTurn,
    Harness,
    _config,
    _message,
)
from tests.unit.nodes.node_agent_message_effect.agent_directory_fakes import (
    FakeAgentDirectory,
    make_agent,
)
from tests.unit.nodes.node_agent_message_effect.conftest import FakeBus, message_fields

pytestmark = pytest.mark.unit


def _rejection(sender: str, reason: Reason) -> ModelAgentMessageRejection:
    return ModelAgentMessageRejection(
        sender=sender, message_id="id-1", thread=THREAD, reason=reason
    )


def test_later_work_cannot_skip_an_approved_sender_awaiting_verification() -> None:
    # One read memoizes each sender's lookup. Only a different sender can
    # verify in this batch while the relay registration is unavailable.
    h = Harness(
        _config(allowed_senders=(RELAY, "second"), lookback_seconds=5), FakeTurn()
    )
    h.now = FIXED_NOW + timedelta(seconds=20)
    h.node.rejections.append(_rejection(RELAY, Reason.UNKNOWN_SENDER))
    h.node.topic.append(_message(19, sender="second", text="later work"))
    first = h.run()
    assert first.answered == ("id-19",)
    assert first.awaiting_registration == 1
    assert [r.message_id for r in first.refused] == ["id-1"]
    assert len(h.turn.prompts) == 1
    assert "later work" in h.turn.prompts[0]
    assert "id-1" not in h.state.attempts
    assert first.retry_after_seconds is None or first.retry_after_seconds > 0

    # A second pass after a restart still cannot spend a turn or advance
    # the cursor beyond the missing record while the lookup fails.
    h.state = ModelAgentWakeState.model_validate_json(h.state.model_dump_json())
    h.now += timedelta(seconds=h.config.safety_pass_seconds)
    second = h.run()
    assert second.answered == ()
    assert second.awaiting_registration == 1
    assert second.refused == ()
    assert len(h.turn.prompts) == 1
    assert second.retry_after_seconds is None or second.retry_after_seconds > 0

    # The same record becomes visible once the verifier accepts it.
    # FakeAgentMessageNode filters by the actual persisted read cursor.
    h.node.rejections.clear()
    h.node.topic.insert(0, _message(1, text="original work"))
    h.now += timedelta(seconds=h.config.safety_pass_seconds)
    assert h.run().answered == ("id-1",)
    assert h.run().answered == ()
    assert len(h.turn.prompts) == len(h.answers) == 2
    assert "original work" in h.turn.prompts[1]
    assert [answer.to for answer in h.answers] == ["second", RELAY]
    assert h.node.reads == 4
    assert h.state.since == FIXED_NOW + timedelta(seconds=14)


@pytest.mark.parametrize(
    ("sender", "reason"),
    [
        (RELAY, Reason.SENDER_MISMATCH),
        (RELAY, Reason.MISSING_PROOF),
        ("unlisted", Reason.UNKNOWN_SENDER),
    ],
)
def test_permanent_refusals_do_not_hold_back_the_cursor(
    sender: str, reason: Reason
) -> None:
    h = Harness(_config(lookback_seconds=5), FakeTurn())
    h.now = FIXED_NOW + timedelta(seconds=20)
    h.node.rejections.append(_rejection(sender, reason))
    h.node.topic.append(_message(19, text="later work"))
    first = h.run()
    assert [r.message_id for r in first.refused] == ["id-1"]
    assert first.answered == ("id-19",)
    assert first.retry_after_seconds is None
    assert first.awaiting_registration == 0
    assert h.state.since == FIXED_NOW + timedelta(seconds=14)
    assert h.run().answered == ()
    assert len(h.turn.prompts) == len(h.answers) == 1


def test_unsigned_traffic_cannot_displace_a_waiting_single_sender_assignment() -> None:
    h = Harness(_config(lookback_seconds=5), FakeTurn())
    h.now = FIXED_NOW + timedelta(seconds=20)
    h.node.rejections.append(_rejection(RELAY, Reason.UNKNOWN_SENDER))
    h.node.topic.append(_message(19, verified=False, text="unsigned noise"))
    h.run()
    assert h.turn.prompts == []
    assert h.state.turns_at == ()
    h.node.rejections.clear()
    h.node.topic.insert(0, _message(1, text="original work"))
    assert h.run().answered == ("id-1",)
    assert h.run().answered == ()
    assert len(h.turn.prompts) == len(h.answers) == 1
    assert "original work" in h.turn.prompts[0]


def test_rate_limit_cannot_advance_past_the_earlier_unverified_record() -> None:
    h = Harness(
        _config(allowed_senders=(RELAY, "second"), max_turns_per_hour=1), FakeTurn()
    )
    h.now = FIXED_NOW + timedelta(seconds=20)
    h.state = h.state.model_copy(update={"turns_at": (h.now,)})
    h.node.rejections.append(_rejection(RELAY, Reason.UNKNOWN_SENDER))
    h.node.topic.append(_message(19, sender="second"))
    report = h.run()
    assert report.retry_after_seconds is not None
    assert report.retry_after_seconds > 0
    assert h.turn.prompts == []
    h.node.rejections.clear()
    h.node.topic.insert(0, _message(1))
    h.now += timedelta(hours=1, seconds=1)
    assert h.run().answered == ("id-1",)
    h.now += timedelta(hours=1, seconds=1)
    assert h.run().answered == ("id-19",)
    assert len(h.turn.prompts) == len(h.answers) == 2


def test_listener_can_report_missing_public_records_without_a_prompt_or_signing_key() -> (
    None
):
    directory = FakeAgentDirectory()
    config = _config()
    assert (
        asyncio.run(runtime_agent_wake._public_lookup(config, lambda: directory))
        == "unresolved"
    )
    directory.registered[RELAY] = make_agent(RELAY, "test-only").registered()
    assert (
        asyncio.run(runtime_agent_wake._public_lookup(config, lambda: directory))
        == "resolved"
    )
    assert directory.held_keys == {}


def test_directory_fault_is_not_a_bus_failure_or_a_log_of_the_exception(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def unavailable() -> FakeAgentDirectory:
        raise OSError("do not expose this diagnostic")

    assert (
        asyncio.run(runtime_agent_wake._public_lookup(_config(), unavailable))
        == "unavailable"
    )
    assert capsys.readouterr() == ("", "")


def test_timeout_after_publication_never_repeats_the_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    h = Harness(_config(), FakeTurn())
    send = h.node.send

    def timeout(message: ModelAgentMessage) -> None:
        send(message)
        raise TimeoutError

    monkeypatch.setattr(h.node, "send", timeout)
    h.node.topic.append(_message(1))
    assert h.run().failed[0].cause == "send_timeout"
    h.run()
    assert len(h.turn.prompts) == len(h.answers) == 1


@pytest.mark.parametrize(
    ("newer", "withdraw", "reply_outage", "legacy"),
    [
        (1, False, None, True),
        (501, False, None, True),
        (501, True, None, True),
        (1, False, "missing", True),
        (1, False, "missing", False),
        (1, False, "denied", True),
        (1, False, "denied", False),
        (1, False, "during", True),
        (1, False, "during", False),
        (1, False, "owner", True),
        (1, False, "owner", False),
        (1, False, "rotate", True),
        (1, False, "rotate", False),
    ],
)
def test_signed_request_survives_registry_outage_and_checkpoint_restart(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    newer: int,
    withdraw: bool,
    reply_outage: str | None,
    legacy: bool,
) -> None:
    monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_ONLY", "true")
    relay = make_agent(RELAY, "User:test-relay")
    hermes = make_agent("hermes", "User:test-hermes")
    directory = FakeAgentDirectory(
        registered={RELAY: relay.registered(), "hermes": hermes.registered()},
        held_keys={RELAY: relay.signing_key()},
    )
    bus = FakeBus()
    login = relay.principal
    handler = HandlerAgentMessage(
        emitter=HandlerEventEmitEffect(
            publish_adapter=bus, spool_dir=tmp_path / "spool"
        ),
        bus=bus,
        registry=directory,
        signing_keys=directory,
        login_principal=lambda: login,
    )
    now = FIXED_NOW + timedelta(seconds=1)
    runtime = replace(
        bus_runtime(
            BusSettings(bus="inmemory"),
            node_factory=lambda: agent_message_node_factory(lambda: handler),
        ),
        clock=lambda: now,
    )
    request = runtime.send(
        ModelAgentMessageSendRequest(
            sender=RELAY,
            to="hermes",
            thread=THREAD,
            kind="question",
            text="original assignment",
            platform="other",
        )
    )
    if withdraw:
        # The signed withdrawal sorts after the entire page of later traffic.
        now += timedelta(seconds=60)
        runtime.send(
            ModelAgentMessageSendRequest(
                sender=RELAY,
                to="hermes",
                thread=THREAD,
                kind="retract",
                target_message_id=request.message.message_id,
                text="withdraw",
                platform="other",
            )
        )
        now -= timedelta(seconds=60)
    # The receiving host has its own signing key, but cannot resolve the
    # relay's public record until after the first pass.
    login = hermes.principal
    directory.held_keys = {"hermes": hermes.signing_key()}
    registration = directory.registered.pop(RELAY)
    now += timedelta(seconds=18)
    unsigned = message_fields(
        **{
            "from": RELAY,
            "to": "hermes",
            "thread": THREAD,
            "sent_at": now.isoformat(),
            "text": "unsigned noise",
        }
    )
    for index in range(newer):
        unsigned["text"] = f"unsigned noise {index}"
        bus.records.append((bus.records[0][0], json.dumps(unsigned).encode()))
    path = tmp_path / "checkpoint.json"
    runtime_agent_wake.write_state(
        path, ModelAgentWakeState(started_at=FIXED_NOW, since=FIXED_NOW)
    )
    turn = FakeTurn()

    def run_pass() -> ModelAgentWakeReport:
        return HandlerAgentWake().handle(
            ModelAgentWakeRequest(
                config=_config(lookback_seconds=5),
                state=runtime_agent_wake.read_state(path),
            ),
            runtime=runtime,
            turn=turn,
            checkpoint=lambda state: runtime_agent_wake.write_state(path, state),
            clock=lambda: now,
        )

    first = run_pass()
    assert first.awaiting_registration == 1 + int(withdraw)
    assert first.unverified == newer
    assert turn.prompts == []
    directory.registered[RELAY] = registration
    if reply_outage == "owner":
        real_turn = turn.run

        def change_login(prompt: str) -> str:
            nonlocal login
            login = relay.principal
            return real_turn(prompt)

        with monkeypatch.context() as outage:
            outage.setattr(directory, "legacy_allowed", legacy)
            outage.setattr(turn, "run", change_login)
            failed = run_pass()
        login = hermes.principal
        assert not failed.answered
        assert len(bus.records) == newer + 1
        retry = run_pass()
        assert (
            failed.failed[0].cause,
            len(turn.prompts),
            len(bus.records) - newer - 1,
        ) == ("send_sender_mismatch", 1, 0)
        assert not retry.answered
        assert request.message.message_id in failed.state.handled
        return
    if reply_outage in ("during", "rotate"):
        real_turn = turn.run

        def lose_signer(prompt: str) -> str:
            nonlocal hermes
            if reply_outage == "rotate":
                hermes = make_agent("hermes", hermes.principal, key_id="hermes-key-2")
                directory.registered["hermes"] = hermes.registered()
            else:
                directory.held_keys.clear()
            return real_turn(prompt)

        with monkeypatch.context() as outage:
            outage.setattr(directory, "legacy_allowed", legacy)
            outage.setattr(turn, "run", lose_signer)
            failed = run_pass()
            assert failed.failed[0].cause == "send_reply_signer_unavailable"
            assert not failed.answered
            assert len(bus.records) == newer + 1
            assert failed.state.attempts == {request.message.message_id: 1}
            assert run_pass().awaiting_reply_signer
            assert len(turn.prompts) == 1
        directory.held_keys = {"hermes": hermes.signing_key()}
    elif reply_outage:
        # Incoming verification recovered first. Do not spend a turn, consume
        # the assignment or let a legacy answer escape without a signature.
        async def denied(name: str) -> None:
            raise PermissionError("reply signer unavailable")

        with monkeypatch.context() as outage:
            outage.setattr(directory, "legacy_allowed", legacy)
            if reply_outage == "denied":
                outage.setattr(directory, "signing_key", denied)
            else:
                outage.delitem(directory.held_keys, "hermes")
            for _ in range(2):
                blocked = run_pass()
                assert not turn.prompts
                assert blocked.awaiting_reply_signer
                assert blocked.held == 1
                assert not blocked.state.turns_at
                assert not blocked.answered
                assert request.message.message_id not in blocked.state.handled
                assert not blocked.state.attempts
                assert len(bus.records) == newer + 1
    if newer > 500:
        # The ordinary inbox keeps its newest records. The wake path sees
        # the oldest unhandled assignment even when a whole page arrived later.
        ordinary = runtime.read(
            ModelAgentMessageReadRequest(to="hermes", thread=THREAD, limit=1000)
        )
        # A withdrawal takes one slot in the page and is hidden on display.
        assert len(ordinary.messages) == 500 - int(withdraw)
        assert all(not m.sender_verified for m in ordinary.messages)
    recovered = run_pass()
    if withdraw:
        assert not recovered.answered
        assert not run_pass().answered
        assert not turn.prompts
        return
    assert recovered.answered == (request.message.message_id,)
    assert len(first.refused) + len(recovered.refused) == newer + 1
    repeated = run_pass()
    assert repeated.answered == ()
    assert not repeated.refused
    assert repeated.state.since == now - timedelta(seconds=5)
    assert len(turn.prompts) == (2 if reply_outage in ("during", "rotate") else 1)
    prompt = turn.prompts[-1]
    assert "original assignment" in prompt
    assert "unsigned noise" not in prompt
    replies = runtime.read(ModelAgentMessageReadRequest(to=RELAY, thread=THREAD))
    [answer] = replies.messages
    assert answer.sender_verified
    assert answer.sender == "hermes"
    assert answer.kind.value == "answer"
    assert answer.text == "@claude-code:main four"
    assert len(bus.records) == newer + 2
