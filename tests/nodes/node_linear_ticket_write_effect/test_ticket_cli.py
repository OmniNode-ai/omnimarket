# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI commands publish typed payloads and return bus coordinates, without MCP."""

from __future__ import annotations

import contextlib
import json
from dataclasses import dataclass
from pathlib import Path

import pytest
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.ticket import ticket_cli
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteRequest,
)

pytestmark = pytest.mark.unit


@dataclass
class Message:
    value: bytes
    partition: int = 2
    offset: str = "42"


class Bus:
    def __init__(self, *, fail=False, answer=True):
        self.callbacks = {}
        self.commands = []
        self.fail = fail
        self.answer = answer

    async def subscribe(
        self, topic, node_identity=None, on_message=None, *, group_id=None
    ):
        # OMN-21818: a ticket call reads its terminals with no consumer group, so a
        # grouped subscribe is a regression that would leave an Empty group per call.
        raise AssertionError(f"ticket CLI joined a consumer group on {topic}")

    async def subscribe_ungrouped(self, topic, on_message):
        self.callbacks[topic] = on_message

        async def unsubscribe():
            del self.callbacks[topic]

        return unsubscribe

    async def publish(self, topic, key, value, headers=None):
        topics = ticket_cli.load_ticket_topics()
        assert topic == topics.command
        assert topics.success in self.callbacks
        assert topics.failure in self.callbacks
        envelope = ModelEventEnvelope[dict].model_validate_json(value)
        command = ModelTicketWriteRequest.model_validate(envelope.payload)
        self.commands.append(command)
        if self.answer:
            terminal = ModelEventEnvelope(
                payload={
                    "outcome": "failed" if self.fail else "completed",
                    "operation": command.operation.value,
                },
                parent_envelope_id=envelope.envelope_id,
                correlation_id=command.correlation_id,
            )
            await self.callbacks[topics.failure if self.fail else topics.success](
                Message(terminal.model_dump_json().encode())
            )


def install(monkeypatch, bus):
    @contextlib.asynccontextmanager
    async def opened(_):
        yield bus

    monkeypatch.setattr(ticket_cli, "_open_bus", opened)


@pytest.mark.parametrize(
    ("operation", "args"),
    [
        (
            "create",
            ["--title", "Scratch", "--description", "body", "--parent", "OMN-20595"],
        ),
        ("read", ["OMN-20570"]),
        ("comment", ["OMN-20570", "--body", "proof"]),
        ("transition", ["OMN-20570", "--state", "Canceled"]),
    ],
)
def test_each_operation_publishes_lane_run_and_terminal_coordinates(
    monkeypatch, operation, args
):
    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(
        ticket_cli.ticket_group,
        [operation, *args, "--lane", "lane-a", "--run", "run-a"],
    )
    assert result.exit_code == 0, result.output
    answer = json.loads(result.output)
    assert answer["receipt"]["terminal_partition"] == 2
    assert answer["receipt"]["terminal_offset"] == "42"
    assert answer["receipt"]["terminal_envelope_id"]
    assert bus.commands[0].requested_by_lane == "lane-a"
    assert bus.commands[0].requested_by_run == "run-a"
    assert bus.commands[0].operation == operation
    assert bus.callbacks == {}


def test_description_file_preserves_crlf_and_stable_replay_key(
    monkeypatch, tmp_path: Path
):
    body = b"created-by-lane: lane-a\r\n\r\nGate: OmniNode-ai/omnimarket ci.yml\r\n"
    path = tmp_path / "body.txt"
    path.write_bytes(body)
    bus = Bus()
    install(monkeypatch, bus)
    for _ in range(2):
        result = CliRunner().invoke(
            ticket_cli.ticket_group,
            [
                "create",
                "--title",
                "Scratch",
                "--description-file",
                str(path),
                "--lane",
                "lane-a",
            ],
        )
        assert result.exit_code == 0
    a, b = bus.commands
    assert a.description.encode() == body
    assert a.idempotency_key == b.idempotency_key
    assert a.correlation_id != b.correlation_id


def test_failed_terminal_and_timeout_are_distinct(monkeypatch):
    bus = Bus(fail=True)
    install(monkeypatch, bus)
    failed = CliRunner().invoke(
        ticket_cli.ticket_group, ["read", "OMN-20570", "--lane", "lane-a"]
    )
    assert failed.exit_code == 1
    assert json.loads(failed.output)["failed"] is True
    bus = Bus(answer=False)
    install(monkeypatch, bus)
    timeout = CliRunner().invoke(
        ticket_cli.ticket_group,
        ["read", "OMN-20570", "--lane", "lane-a", "--timeout-s", "0.1"],
    )
    assert timeout.exit_code == 75
    assert json.loads(timeout.output)["status"] == "no_terminal"
    assert len(bus.commands) == 1
    assert bus.callbacks == {}


def test_missing_bus_config_names_its_fix(monkeypatch):
    """A host with no lane declaration reads the remedy, not a bare bus_unavailable."""
    detail = (
        "the lane declaration config/lab/ci_bus_lanes.yaml does not exist "
        "(with no workspace config root declared, set ONEX_WORKSPACE_CONFIG_ROOT)"
    )

    @contextlib.asynccontextmanager
    async def refused(_):
        if detail:
            raise LabRunBusError(detail)
        yield

    monkeypatch.setattr(ticket_cli, "_open_bus", refused)
    result = CliRunner().invoke(
        ticket_cli.ticket_group, ["read", "OMN-20570", "--lane", "lane-a"]
    )
    assert result.exit_code == 69
    answer = json.loads(result.output)
    assert answer["status"] == "bus_unavailable"
    assert answer["detail"] == detail
    assert "ONEX_WORKSPACE_CONFIG_ROOT" in answer["fix"]


@pytest.mark.parametrize(
    ("operation", "args", "expected"),
    [
        ("read", ["OMN-20570"], 60.0),
        ("comment", ["OMN-20570", "--body", "x"], 60.0),
        ("transition", ["OMN-20570", "--state", "Done"], 570.0),
    ],
)
def test_default_wait_covers_the_done_gate_verifier_run(
    monkeypatch, operation, args, expected
):
    """A Done transition runs a verifier of up to 540 s (done_write_verify_seconds, OMN-26927); the default wait outlasts it."""
    waits: list[float] = []

    class Caller:
        def __init__(self, _bus):
            pass

        async def call_topics(self, *, timeout_s, **_kwargs):
            waits.append(timeout_s)
            raise TimeoutError

    install(monkeypatch, Bus())
    monkeypatch.setattr(ticket_cli, "ScmBusCaller", Caller)
    result = CliRunner().invoke(
        ticket_cli.ticket_group, [operation, *args, "--lane", "lane-a"]
    )
    assert result.exit_code == 75
    assert waits == [expected]
    explicit = CliRunner().invoke(
        ticket_cli.ticket_group,
        [operation, *args, "--lane", "lane-a", "--timeout-s", "7"],
    )
    assert explicit.exit_code == 75
    assert waits[-1] == 7.0


def test_append_criteria_verb(monkeypatch, tmp_path: Path):
    line = "- [ ] AC7: a verb sends the criterion -- falsifier: uv run pytest -q"
    line_file = tmp_path / "line.txt"
    line_file.write_text(line, encoding="utf-8")
    base = ["append-criteria", "OMN-20570", "--label", "AC7", "--lane", "lane-a"]

    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(ticket_cli.ticket_group, [*base, "--line", line])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["receipt"]["terminal_offset"] == "42"
    command = bus.commands[0]
    assert command.operation == "append_criteria"
    assert command.ticket_id == "OMN-20570"
    assert command.criterion_label == "AC7"
    assert command.criterion_line == line
    assert command.requesting_principal == ""

    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(
        ticket_cli.ticket_group,
        [*base, "--line-file", str(line_file), "--requesting-principal", "alice"],
    )
    assert result.exit_code == 0, result.output
    assert bus.commands[0].criterion_line == line
    assert bus.commands[0].requesting_principal == "alice"

    bus = Bus(fail=True)
    install(monkeypatch, bus)
    result = CliRunner().invoke(ticket_cli.ticket_group, [*base, "--line", line])
    assert result.exit_code == 1, result.output
    assert bus.commands[0].operation == "append_criteria"


@pytest.mark.parametrize("ending", ["", "\n", "\r\n"], ids=["none", "lf", "crlf"])
def test_append_criteria_line_file_ending_is_stripped(
    monkeypatch, tmp_path: Path, ending: str
):
    line = "- [ ] AC7: a verb sends the criterion -- falsifier: uv run pytest -q"
    line_file = tmp_path / "line.txt"
    line_file.write_bytes((line + ending).encode("utf-8"))
    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(
        ticket_cli.ticket_group,
        [
            "append-criteria",
            "OMN-20570",
            "--label",
            "AC7",
            "--lane",
            "lane-a",
            "--line-file",
            str(line_file),
        ],
    )
    assert result.exit_code == 0, result.output
    assert bus.commands[0].criterion_line == line


def test_append_criteria_line_file_ending_two_lines_is_refused(
    monkeypatch, tmp_path: Path
):
    line_file = tmp_path / "line.txt"
    line_file.write_bytes(b"- [ ] AC7: first\nsecond line\n")
    bus = Bus()
    install(monkeypatch, bus)
    result = CliRunner().invoke(
        ticket_cli.ticket_group,
        [
            "append-criteria",
            "OMN-20570",
            "--label",
            "AC7",
            "--lane",
            "lane-a",
            "--line-file",
            str(line_file),
        ],
    )
    assert result.exit_code == 2, result.output
    assert bus.commands == []
