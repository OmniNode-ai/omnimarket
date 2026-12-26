# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28329: a lab reading over the bus is answered with one recorded event or one typed refusal."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.handlers.ticket import ticket_cli
from omnimarket.models.criterion_reading import (
    ModelCriterionReading,
    ModelCriterionReadingRecordCommand,
    ModelCriterionReadingRecorded,
    ModelCriterionReadingRefused,
)
from omnimarket.nodes.node_criterion_reading_record_effect.handlers import (
    handler_criterion_reading_record as record_handler,
)
from omnimarket.occ_contract_pin import criterion_hash
from omnimarket.protocols.protocol_ledger_rows_reader import LedgerReadError

pytestmark = pytest.mark.unit

LANE = "q-second-worker"
AUTHOR = "q-author"
CLAIM = f"2026-12-26T10:00:00Z | CLAIM | lane={LANE} | ticket=OMN-1 | x"
AUTHORED = (
    f"2026-12-26T08:00:00Z | MSG | from={AUTHOR} | ticket=OMN-1 | pr=omnimarket#1 | x"
)
CRITERION = "AC4: integrated: the event is read back"


class _Ledger:
    def __init__(
        self,
        lane: tuple[str, ...] = (CLAIM,),
        ticket: tuple[str, ...] = (AUTHORED, CLAIM),
        fail: bool = False,
    ) -> None:
        self._lane, self._ticket, self._fail = lane, ticket, fail

    def rows(self, **asked: Any) -> tuple[str, ...]:
        if self._fail:
            raise LedgerReadError("reader exited 3")
        return self._ticket if asked.get("ticket") else self._lane

    def open_claims(self, **_: Any) -> tuple[str, ...]:
        return ()


def _reading(**over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "ticket_id": "OMN-1",
        "label": "AC4",
        "criterion_hash": "a" * 64,
        "verdict": "met",
        "revisions": [{"repository": "omnimarket", "commit": "b" * 40}],
        "running_path": "node_x",
        "running_line": "node_x answered ok",
        "command": "onex run-node node_x",
        "expected": {"comparison": "contains", "value": "ok"},
        "read_at": "2026-12-26T11:00:00Z",
        "reader_lane": LANE,
        "reader_run": "run-1",
        "bound_check": "dod-1",
    }
    body.update(over)
    return {key: value for key, value in body.items() if value is not None}


def _use(ledger: _Ledger) -> Any:
    """The handler, reading ``ledger`` as its work record."""
    record_handler.SubprocessLedgerRowsReader = lambda _: ledger
    return record_handler.HandlerCriterionReadingRecord()


@pytest.fixture(autouse=True)
def _restore_reader(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        record_handler,
        "SubprocessLedgerRowsReader",
        record_handler.SubprocessLedgerRowsReader,
    )


async def _answer(reading: dict[str, Any], ledger: _Ledger | None = None) -> Any:
    command = ModelCriterionReadingRecordCommand(
        correlation_id=uuid4(), reading=reading
    )
    return await _use(ledger or _Ledger()).handle(command)


async def test_whole_or_refused_whole_reading_is_recorded_with_every_field() -> None:
    answer = await _answer(_reading())
    assert isinstance(answer, ModelCriterionReadingRecorded)
    recorded = answer.reading.model_dump(mode="json")
    assert set(recorded) == set(ModelCriterionReading.model_fields)
    for name, value in _reading().items():
        assert recorded[name] == value
    assert recorded["reader_started_at"] == "2026-12-26T10:00:00Z"


@pytest.mark.parametrize(
    ("over", "reason", "field"),
    [
        ({"command": None}, "reading_incomplete", "command"),
        ({"revisions": []}, "reading_incomplete", "revisions"),
        ({"reader_run": " "}, "reading_incomplete", "reader_run"),
        ({"running_path": ""}, "reading_incomplete", "running_path"),
        ({"running_line": "it failed"}, "reading_contradicts", "running_line"),
        ({"read_at": "2026-12-26T09:00:00Z"}, "reading_contradicts", "read_at"),
        (
            {"revisions": [{"repository": "r", "commit": "b" * 40}] * 2},
            "reading_contradicts",
            "revisions",
        ),
        ({"reader_lane": AUTHOR}, "reader_is_author", "reader_lane"),
    ],
)
async def test_whole_or_refused_names_the_field(
    over: dict[str, Any], reason: str, field: str
) -> None:
    ledger = _Ledger(
        lane=(
            CLAIM,
            f"2026-12-26T07:00:00Z | CLAIM | lane={AUTHOR} | ticket=OMN-1 | x",
        )
    )
    answer = await _answer(_reading(**over), ledger)
    assert isinstance(answer, ModelCriterionReadingRefused)
    assert (answer.reason.value, answer.field) == (reason, field)
    assert (answer.ticket_id, answer.label) == ("OMN-1", "AC4")


async def test_reader_start_is_never_taken_from_the_request() -> None:
    answer = await _answer(_reading(reader_started_at="2026-12-26T01:00:00Z"))
    assert isinstance(answer, ModelCriterionReadingRefused)
    assert answer.field == "reader_started_at"


async def test_reader_start_not_found_and_unread_have_their_own_reasons() -> None:
    not_found = await _answer(_reading(), _Ledger(lane=()))
    unread = await _answer(_reading(), _Ledger(fail=True))
    assert not_found.reason.value == "reader_start_not_found"
    assert unread.reason.value == "work_record_unread"
    assert not_found.field == unread.field == "reader_started_at"


class _Message:
    partition = 0
    offset = "1"

    def __init__(self, value: bytes) -> None:
        self.value = value


class _Bus:
    """Answers the ticket read, then runs the real handler for the record command."""

    def __init__(self, ledger: _Ledger | None = None, silent: bool = False) -> None:
        self.ledger, self.silent = ledger or _Ledger(), silent
        self.callbacks: dict[str, Any] = {}
        self.sent: list[ModelCriterionReadingRecordCommand] = []

    async def subscribe(self, topic: str, *_: Any, **__: Any) -> Any:
        raise AssertionError(f"the command joined a consumer group on {topic}")

    async def subscribe_ungrouped(self, topic: str, on_message: Any) -> Any:
        self.callbacks[topic] = on_message

        async def unsubscribe() -> None:
            self.callbacks.pop(topic, None)

        return unsubscribe

    async def publish(self, topic: str, key: bytes, value: bytes, headers=None) -> None:
        envelope = ModelEventEnvelope[dict].model_validate_json(value)
        correlation_id = envelope.payload["correlation_id"]
        read = ticket_cli.load_ticket_topics()
        if topic == read.command:
            body = {
                "correlation_id": correlation_id,
                "result": {
                    "description_body": f"## Acceptance criteria\n\n- [ ] {CRITERION}\n"
                },
            }
            await self.callbacks[read.success](
                _Message(json.dumps({"payload": body}).encode())
            )
            return
        record = ticket_cli.load_ticket_topics("node_criterion_reading_record_effect")
        assert topic == record.command
        command = ModelCriterionReadingRecordCommand.model_validate(envelope.payload)
        self.sent.append(command)
        if self.silent:
            return
        answer = await _use(self.ledger).handle(command)
        done = (
            record.success
            if isinstance(answer, ModelCriterionReadingRecorded)
            else record.failure
        )
        payload = answer.model_dump(mode="json")
        await self.callbacks[done](_Message(json.dumps({"payload": payload}).encode()))


def _run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, bus: _Bus, **over: Any
) -> Any:
    @contextlib.asynccontextmanager
    async def opened(_: dict[str, object]) -> Any:
        yield bus

    monkeypatch.setattr(ticket_cli, "_open_bus", opened)
    path = tmp_path / "reading.yaml"
    path.write_text(json.dumps(_reading(**{"criterion_hash": None, **over})))
    return CliRunner().invoke(
        ticket_cli.ticket_group, ["record-reading", str(path), "--timeout-s", "1"]
    )


def test_command_line_sends_the_hash_of_the_live_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bus = _Bus()
    done = _run(monkeypatch, tmp_path, bus)
    assert done.exit_code == 0, done.output
    assert bus.sent[0].reading["criterion_hash"] == criterion_hash(CRITERION)
    terminal = json.loads(done.output.strip().splitlines()[-1])
    assert terminal["payload"]["reading"]["criterion_hash"] == criterion_hash(CRITERION)


def test_command_line_ends_nonzero_on_refusal_and_on_no_answer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused = _run(monkeypatch, tmp_path, _Bus(_Ledger(lane=())))
    assert refused.exit_code == 1, refused.output
    silent = _run(monkeypatch, tmp_path, _Bus(silent=True))
    assert silent.exit_code == 75, silent.output
    stated = _run(monkeypatch, tmp_path, _Bus(), criterion_hash="c" * 64)
    assert stated.exit_code == 2
    missing = _run(monkeypatch, tmp_path, _Bus(), label="AC9")
    assert missing.exit_code == 1
