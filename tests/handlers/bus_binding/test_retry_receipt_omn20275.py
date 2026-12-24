# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A retried append is answered under the id it was asked with (OMN-20275).

The publisher sends a retry under the unanswered first attempt's request id, so the ledger host answers for that
id. A caller refuses a receipt for an id it did not ask with (exit 70, "the row was not written"), although the
row was written, and writers who obeyed appended it twice.

These tests cross the seam: the real ``append`` command prints the receipt, and the caller's real receipt check
(``PublisherSender``) reads it. Only the ledger host behind the bus and the process boundary are stood in for.
"""

from __future__ import annotations

import json
import subprocess
import uuid
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from omnimarket.handlers.bus_binding import outbox
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_ledger_outbox_drain_effect.adapters import (
    adapter_publisher_sender,
)
from omnimarket.nodes.node_ledger_outbox_drain_effect.handlers.handler_outbox_drain import (
    HandlerOutboxDrain,
    SendResult,
    outbox_dir,
)
from omnimarket.nodes.node_ledger_outbox_drain_effect.models.model_outbox_drain import (
    ModelOutboxDrainRequest,
)
from omnimarket.work_ledger_bus import cli as bus_cli
from tests.unit.bus_binding.test_bus_binding_fallback import LANE, _Switch
from tests.unit.bus_binding.test_bus_binding_fallback import (
    workspace as workspace,
)

pytestmark = pytest.mark.unit

WRITER = "retrying-writer"


class _LedgerHost:
    """The ledger host behind the bus: a row lands once per request id, and its answer can be lost."""

    def __init__(self) -> None:
        self.answers = True
        self.lands = True
        self.landed: dict[uuid.UUID, str] = {}

    def caller(self, bus: object, *, principal: str) -> _LedgerHost:
        del bus, principal
        return self

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt:
        del timeout_s
        held = request.request_id in self.landed
        if self.lands:
            self.landed.setdefault(request.request_id, request.rows)
        if not self.answers:
            raise TimeoutError
        return ModelWorkLedgerAppendReceipt(
            request_id=request.request_id,
            status=EnumWorkLedgerAppendStatus.DUPLICATE
            if held
            else EnumWorkLedgerAppendStatus.ACCEPTED,
            exit_code=0,
            message="already appended" if held else "appended",
            ledger_lines=[1],
            ledger_host="ledger-host",
            duration_ms=1,
        )

    async def stop(self) -> None:
        return None


class _Writer:
    """A caller of the publisher: it stamps its row and judges the receipt with the real receipt check."""

    def __init__(self, workspace: Path, switch: _Switch) -> None:
        self.switch = switch
        self.sender = adapter_publisher_sender.PublisherSender(
            [
                "publisher",
                "append",
                "--bus-lane",
                LANE,
                "--omnibase-path",
                str(workspace),
            ],
            lane=WRITER,
            host="writer-host",
        )

    @staticmethod
    def rows(request_id: uuid.UUID, words: str = "the row") -> str:
        return (
            f"2026-12-23T15:03:05Z | STATUS | lane={WRITER} | ticket=OMN-20275"
            f" | req={request_id} | {words}"
        )

    def send(self, request_id: uuid.UUID, words: str = "the row") -> SendResult:
        return self.sender(self.rows(request_id, words), str(request_id))


def _run_publisher_in_process(
    argv: Sequence[str], *, input: str, **_: object
) -> subprocess.CompletedProcess[str]:
    done = CliRunner().invoke(bus_cli.work_ledger_group, list(argv[1:]), input=input)
    return subprocess.CompletedProcess(argv, done.exit_code, done.stdout, done.stderr)


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _LedgerHost:
    ledger_host = _LedgerHost()
    monkeypatch.setattr(bus_cli, "bound_lane_principal", lambda: "principal")
    monkeypatch.setattr(bus_cli, "WorkLedgerAppendCaller", ledger_host.caller)
    monkeypatch.setattr(
        adapter_publisher_sender,
        "subprocess",
        SimpleNamespace(
            run=_run_publisher_in_process, TimeoutExpired=subprocess.TimeoutExpired
        ),
    )
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    return ledger_host


@pytest.fixture
def writer(workspace: Path, monkeypatch: pytest.MonkeyPatch) -> _Writer:
    switch = _Switch()
    switch.up = True
    monkeypatch.setattr(bus_cli, "open_lab_run_bus", switch)
    return _Writer(workspace, switch)


def _first_attempt_unanswered(
    host: _LedgerHost, writer: _Writer, *, landed: bool
) -> uuid.UUID:
    first = uuid.uuid4()
    host.answers, host.lands = False, landed
    unanswered = writer.send(first)
    assert unanswered.exit_code == 75
    assert unanswered.receipt == {"status": "pending", "request_id": str(first)}
    host.answers, host.lands = True, True
    return first


@pytest.mark.parametrize(
    ("landed", "status"), [(False, "accepted"), (True, "duplicate")]
)
def test_retry_is_answered_under_the_asked_id(
    host: _LedgerHost, writer: _Writer, landed: bool, status: str
) -> None:
    first = _first_attempt_unanswered(host, writer, landed=landed)
    asked = uuid.uuid4()

    answer = writer.send(asked)

    assert answer.exit_code == 0, answer.stderr
    assert answer.receipt is not None
    assert answer.receipt["status"] == status
    assert answer.receipt["request_id"] == str(asked)
    assert answer.receipt["reused_request_id"] == str(first)
    ModelWorkLedgerAppendReceipt.model_validate(answer.receipt)
    assert host.landed == {first: writer.rows(first)}


def test_retry_that_times_out_is_spooled_and_lands_once(
    host: _LedgerHost, writer: _Writer, tmp_path: Path
) -> None:
    first = _first_attempt_unanswered(host, writer, landed=False)
    asked = uuid.uuid4()
    host.answers, host.lands = False, False

    answer = writer.send(asked)

    assert answer.exit_code == 0, answer.stderr
    assert answer.receipt is not None
    assert answer.receipt["status"] == "spooled"
    assert answer.receipt["request_id"] == str(asked)
    assert answer.receipt["reused_request_id"] == str(first)
    queued = outbox.pending(tmp_path / "state")
    assert [(r.request_id, r.rows) for _, r in queued] == [(first, writer.rows(first))]

    host.answers, host.lands = True, True
    later = uuid.uuid4()
    assert writer.send(later, "another row").exit_code == 0

    assert host.landed == {
        first: writer.rows(first),
        later: writer.rows(later, "another row"),
    }
    assert outbox.pending_count(tmp_path / "state") == 0


def test_retry_on_a_down_bus_is_spooled_under_the_asked_id(
    host: _LedgerHost, writer: _Writer, tmp_path: Path
) -> None:
    first = _first_attempt_unanswered(host, writer, landed=False)
    asked = uuid.uuid4()
    writer.switch.up = False

    answer = writer.send(asked)

    assert answer.exit_code == 0, answer.stderr
    assert answer.receipt is not None
    assert answer.receipt["status"] == "spooled"
    assert answer.receipt["request_id"] == str(asked)
    assert answer.receipt["reused_request_id"] == str(first)
    assert [r.request_id for _, r in outbox.pending(tmp_path / "state")] == [first]


@pytest.mark.parametrize("landed", [False, True])
def test_outbox_replay_that_meets_an_unsettled_twin_is_settled(
    host: _LedgerHost, writer: _Writer, tmp_path: Path, landed: bool
) -> None:
    """The caller queued its own copy of a row whose first publisher attempt never settled."""
    first = _first_attempt_unanswered(host, writer, landed=landed)
    queued_id = uuid.uuid4()
    ledger = tmp_path / "ledger" / "rows.md"
    directory = outbox_dir(ledger)
    directory.mkdir(parents=True)
    (directory / f"1_{queued_id}.json").write_text(
        json.dumps({"request_id": str(queued_id), "payload": writer.rows(queued_id)}),
        encoding="utf-8",
    )

    result = HandlerOutboxDrain(sender=writer.sender).handle(
        ModelOutboxDrainRequest(ledger_path=str(ledger))
    )

    assert (result.replayed, result.refused, result.remaining) == (1, 0, 0)
    assert not result.stopped
    assert host.landed == {first: writer.rows(first)}
