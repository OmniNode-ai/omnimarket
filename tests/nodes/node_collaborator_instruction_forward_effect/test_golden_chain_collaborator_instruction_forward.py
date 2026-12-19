# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Collaborator instruction forward (OMN-27769): an unanswered instruction is sent once, an answered or sent one never, no overlay no run."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.adapters.command_channel import (
    CommandCollaboratorChannel,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.container.container_collaborator_instruction_forward import (
    create_handler,
    load_forward_keys,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.handlers.handler_collaborator_instruction_forward import (
    HandlerCollaboratorInstructionForward,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_forward_overlay import (
    ModelCollaboratorForwardOverlay,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.models.model_collaborator_instruction import (
    ModelCollaboratorInstruction,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.protocols.protocol_collaborator_channel import (
    ChannelSendError,
    ForwardPorts,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
NODE = "node_collaborator_instruction_forward_effect"
NODE_DIR = REPO / f"src/omnimarket/nodes/{NODE}"
FULL = {
    "instruction_kind": "collaborator-instruction",
    "window_seconds": "3600",
    "lookback_seconds": "172800",
    "collaborator": "example-collaborator",
    "channel": "example-channel",
    "channel_command": "cat",
    "ledger_read_command": "true",
    "ledger_append_command": "true",
    "ledger_host": "example-host",
}


class StoreReader:
    """A settings store holding the named logical values under the contract's key names."""

    def __init__(self, values: dict[str, str]) -> None:
        keys = load_forward_keys()
        self._held = {keys[name]: value for name, value in values.items()}

    def read(self, key_name: str) -> str | None:
        return self._held.get(key_name)


T0 = datetime(2026, 12, 19, 6, 0, tzinfo=UTC)
SEP = " | "


def tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


class RecordingChannel:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[ModelCollaboratorInstruction] = []
        self._fail = fail

    def send(self, instruction: ModelCollaboratorInstruction) -> None:
        if self._fail:
            raise ChannelSendError("down")
        self.sent.append(instruction)


def stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def instruction_row(
    row_id: str, at: datetime, kind: str = "collaborator-instruction"
) -> str:
    return SEP.join(
        [
            stamp(at),
            "MSG",
            "from=orchestrator",
            "to=operator",
            f"id={row_id}",
            f"kind={kind}",
            "cut the release tag",
        ]
    )


def answer_row(row_id: str, at: datetime, sender: str = "operator") -> str:
    return SEP.join([stamp(at), "ACK", f"from={sender}", f"re={row_id}", "done"])


def settings() -> ModelCollaboratorForwardOverlay:
    handler = create_handler(reader=StoreReader(FULL), clock=lambda: T0)
    bound = handler._settings
    assert bound is not None
    return bound


def handler_over(
    ledger: InMemoryLedger, channel: RecordingChannel, at: datetime = T0
) -> HandlerCollaboratorInstructionForward:
    return HandlerCollaboratorInstructionForward(
        settings=settings(),
        ports=ForwardPorts(source=ledger, appender=ledger, channel=channel),
        ports_error="",
        clock=lambda: at,
    )


def run(
    tmp_path: Path, ledger: InMemoryLedger, channel: RecordingChannel, at: datetime = T0
) -> tuple[HandlerCollaboratorInstructionForward, ModelScheduleRunEvent | None]:
    handler = handler_over(ledger, channel, at)
    return handler, handler.handle(tick(at))


def sent_rows(ledger: InMemoryLedger) -> list[str]:
    return [line for line in ledger.lines if SEP + "STATUS" + SEP in line]


def test_unanswered_row_sent(tmp_path: Path) -> None:
    row_id = "2026-12-19T03:00:00Z-orchestrator"
    ledger = InMemoryLedger([instruction_row(row_id, T0 - timedelta(hours=3))])
    channel = RecordingChannel()
    _, event = run(tmp_path, ledger, channel)
    assert event is not None
    assert event.outcome == "completed"
    assert [
        (s.instruction_id, s.collaborator, s.channel, s.text) for s in channel.sent
    ] == [(row_id, "example-collaborator", "example-channel", "cut the release tag")]
    rows = sent_rows(ledger)
    assert len(rows) == 1
    assert f"forwarded={row_id}" in rows[0]
    assert "collaborator=example-collaborator" in rows[0]


def test_second_run_and_answered_row(tmp_path: Path) -> None:
    sent_id, answered_id, young_id = "sent-1", "answered-1", "young-1"
    ledger = InMemoryLedger(
        [
            instruction_row(sent_id, T0 - timedelta(hours=3)),
            instruction_row(answered_id, T0 - timedelta(hours=3)),
            answer_row(answered_id, T0 - timedelta(hours=2, minutes=30)),
            instruction_row(young_id, T0 - timedelta(minutes=10)),
            instruction_row("other-kind", T0 - timedelta(hours=3), kind="ordinary"),
        ]
    )
    first = RecordingChannel()
    run(tmp_path, ledger, first)
    assert [s.instruction_id for s in first.sent] == [sent_id]
    # a fresh handler (a restart) over the ledger that now holds the send row sends nothing
    second = RecordingChannel()
    _, event = run(tmp_path, ledger, second, T0 + timedelta(minutes=30))
    assert event is not None
    assert event.outcome == "completed"
    assert second.sent == []
    assert len(sent_rows(ledger)) == 1
    # an answer from a lane that is not an operator answer does not stop a send
    other = InMemoryLedger(
        [
            instruction_row("x-1", T0 - timedelta(hours=3)),
            answer_row("x-1", T0, "a-peer-lane"),
        ]
    )
    third = RecordingChannel()
    run(tmp_path, other, third)
    assert [s.instruction_id for s in third.sent] == ["x-1"]


def test_failed_send_writes_no_row_and_is_a_failed_run(tmp_path: Path) -> None:
    ledger = InMemoryLedger([instruction_row("a-1", T0 - timedelta(hours=3))])
    _, event = run(tmp_path, ledger, RecordingChannel(fail=True))
    assert event is not None
    assert event.outcome == "failed"
    assert "a-1" in event.detail
    assert sent_rows(ledger) == []


def test_unreadable_ledger_is_a_failed_run_not_an_empty_one(tmp_path: Path) -> None:
    ledger = InMemoryLedger([instruction_row("a-1", T0 - timedelta(hours=3))])
    ledger.read_error = "boom"
    channel = RecordingChannel()
    _, event = run(tmp_path, ledger, channel)
    assert event is not None
    assert event.outcome == "failed"
    assert channel.sent == []


def test_overlay_required_without_settings_nothing_is_sent() -> None:
    handler = create_handler(reader=StoreReader({}), clock=lambda: T0)
    assert handler.handle(tick(T0)) is None


def test_overlay_required_unbound_settings_send_nothing() -> None:
    ledger = InMemoryLedger([instruction_row("a-1", T0 - timedelta(hours=3))])
    channel = RecordingChannel()
    handler = HandlerCollaboratorInstructionForward(
        settings=None,
        ports=ForwardPorts(source=ledger, appender=ledger, channel=channel),
        ports_error="",
        clock=lambda: T0,
    )
    assert handler.handle(tick(T0)) is None
    assert channel.sent == []
    assert sent_rows(ledger) == []


@pytest.mark.parametrize(
    "key",
    [
        "instruction_kind",
        "window_seconds",
        "lookback_seconds",
        "collaborator",
        "channel",
    ],
)
def test_overlay_required_each_setting_has_no_default(key: str) -> None:
    held = {name: value for name, value in FULL.items() if name != key}
    handler = create_handler(reader=StoreReader(held), clock=lambda: T0)
    assert handler.handle(tick(T0)) is None
    assert (
        create_handler(reader=StoreReader(FULL), clock=lambda: T0).handle(tick(T0))
        is not None
    )


@pytest.mark.parametrize(
    "key",
    ["channel_command", "ledger_read_command", "ledger_append_command", "ledger_host"],
)
def test_overlay_required_unset_route_is_a_failed_run(key: str) -> None:
    held = {name: value for name, value in FULL.items() if name != key}
    event = create_handler(reader=StoreReader(held), clock=lambda: T0).handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert load_forward_keys()[key] in event.detail


def test_command_channel_pipes_the_instruction_to_the_command(tmp_path: Path) -> None:
    out = tmp_path / "sent.json"
    script = tmp_path / "channel.sh"
    script.write_text(f"#!/bin/sh\ncat > {out}\n", encoding="utf-8")
    script.chmod(0o755)
    route = settings().channel_route
    channel = CommandCollaboratorChannel(route, {route.command_env: str(script)})
    channel.send(
        ModelCollaboratorInstruction(
            instruction_id="a-1", collaborator="c", channel="ch", text="go"
        )
    )
    assert json.loads(out.read_text("utf-8"))["instruction_id"] == "a-1"


def test_command_channel_nonzero_exit_and_unset_command_are_not_a_send() -> None:
    route = settings().channel_route
    failing = CommandCollaboratorChannel(route, {route.command_env: "false"})
    with pytest.raises(ChannelSendError, match="exit 1"):
        failing.send(
            ModelCollaboratorInstruction(
                instruction_id="a-1", collaborator="c", channel="ch", text="go"
            )
        )
    with pytest.raises(ChannelSendError, match=route.command_env):
        CommandCollaboratorChannel(route, {})


def test_contract_is_scheduled_on_the_runtime_tick() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))
    assert (
        contract["input_subscriptions"][0]["topic"]
        == "onex.intent.platform.runtime-tick.v1"
    )
    assert contract["config"]["collaborator_forward"]["run_interval_seconds"] > 0
    assert set(contract["settings_store"]) >= set(FULL)


def test_contract_terminal_event_is_the_schedule_run_topic() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))
    assert contract["terminal_event"] == "onex.evt.omnimarket.schedule-run.v1"
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.schedule-run.v1"
    ]


def test_handler_builds_with_no_arguments_and_is_unbound() -> None:
    handler = HandlerCollaboratorInstructionForward()
    assert handler.handle(tick(T0)) is None
