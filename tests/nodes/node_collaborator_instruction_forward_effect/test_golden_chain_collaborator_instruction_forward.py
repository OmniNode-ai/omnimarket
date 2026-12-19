# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Collaborator instruction forward (OMN-27769): an unanswered instruction is sent once, an answered or sent one never, no overlay no run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_collaborator_instruction_forward_effect.container.container_collaborator_instruction_forward import (
    create_handler,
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
EXAMPLE = NODE_DIR / "overlay.example.yaml"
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


def environ(tmp_path: Path, overlay_text: str | None = None) -> dict[str, str]:
    (tmp_path / NODE).mkdir(exist_ok=True)
    (tmp_path / NODE / "overlay.yaml").write_text(
        overlay_text if overlay_text is not None else EXAMPLE.read_text("utf-8"),
        encoding="utf-8",
    )
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}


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
    return ModelCollaboratorForwardOverlay.model_validate(
        yaml.safe_load(EXAMPLE.read_text("utf-8"))
    )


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


def test_overlay_required_without_overlay_nothing_is_sent(tmp_path: Path) -> None:
    handler = create_handler(
        environ={"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}, clock=lambda: T0
    )
    assert handler.handle(tick(T0)) is None


def test_overlay_required_unbound_settings_send_nothing(tmp_path: Path) -> None:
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
    ["window_seconds", "collaborator", "channel", "channel_route", "lookback_seconds"],
)
def test_overlay_required_each_key_has_no_default(tmp_path: Path, key: str) -> None:
    declared = yaml.safe_load(EXAMPLE.read_text("utf-8"))
    del declared[key]
    handler = create_handler(
        environ=environ(tmp_path, yaml.safe_dump(declared)), clock=lambda: T0
    )
    assert handler.handle(tick(T0)) is None
    with pytest.raises(ValueError, match=key):
        ModelCollaboratorForwardOverlay.model_validate(declared)


def test_overlay_required_unset_channel_command_is_a_failed_run(
    tmp_path: Path,
) -> None:
    handler = create_handler(environ=environ(tmp_path), clock=lambda: T0)
    event = handler.handle(tick(T0))
    assert event is not None
    assert event.outcome == "failed"
    assert "ONEX_LEDGER_BUS_READ_COMMAND" in event.detail


def test_contract_is_scheduled_on_the_runtime_tick() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))
    assert (
        contract["input_subscriptions"][0]["topic"]
        == "onex.intent.platform.runtime-tick.v1"
    )
    assert contract["runtime"]["schedule_overlay"]["overlay_id"] == NODE
