# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus binding's repair lane and its re-append of refused rows (OMN-27505 AC7, AC8)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.handlers.bus_binding import exception_actor, outbox, recovery
from omnimarket.handlers.bus_binding.guard_ports import local_guard_ports
from omnimarket.models.bus_binding import (
    EnumBusBinding,
    EnumBusBindingState,
    ModelBusBindingDecision,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    ModelAppendCommandResult,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 2, 4, 30, tzinfo=UTC)
WRITER = "writer-a"

# Records each start's argv and accepts it, as the remote-lane runner does.
RUNNER = """\
import pathlib, sys
with pathlib.Path(__file__).with_suffix(".argv").open("a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
"""


def _decision(lane: str) -> ModelBusBindingDecision:
    return ModelBusBindingDecision(
        lane=lane,
        binding=EnumBusBinding.INMEMORY,
        state=EnumBusBindingState.DEGRADED,
        prior_state=EnumBusBindingState.DEGRADED,
        reason="broker timed out",
        observed_at=NOW,
    )


def _refused_file(state_dir: Path, ordinal: int, lane: str, rows: str) -> Path:
    directory = outbox.outbox_dir(state_dir) / outbox.REFUSED_DIRNAME
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{ordinal:020d}_{uuid.uuid4()}.json"
    path.write_text(
        json.dumps(
            {
                "requested_by_lane": lane,
                "requesting_host": "h-test",
                "rows": rows,
                "refusal": {"message": "refused", "exit_code": 65},
            }
        ),
        encoding="utf-8",
    )
    return path


def _emit_outage(state_dir: Path, ordinal: int) -> None:
    recovery.raise_alarm(state_dir, _decision(f"lane-{ordinal}"), outage_seconds=1000)


def _emit_refused(state_dir: Path, ordinal: int) -> None:
    _refused_file(state_dir, ordinal, f"writer-{ordinal}", "x")
    recovery.report_refused_to_writers(state_dir, NOW)


def _emit_from_actor(state_dir: Path, ordinal: int) -> None:
    exception_actor.settle_case(
        state_dir,
        {
            "cls": recovery.OUTAGE_CLASS,
            "key": f"lane=lane-{ordinal}",
            "source": recovery.SOURCE,
            "evidence": "outage_seconds=1000; durable bus health read failed: broker timed out",
        },
        exception_actor.ActorPorts(
            durable_healthy=lambda: False,
            replay_outbox=lambda: 0,
            sleep=lambda _: None,
        ),
        now=NOW,
    )


@pytest.mark.parametrize(
    ("cls", "emit"),
    [
        (recovery.OUTAGE_CLASS, _emit_outage),
        (recovery.REFUSED_CLASS, _emit_refused),
        (recovery.OUTAGE_CLASS, _emit_from_actor),
    ],
    ids=["outage", "outbox-refused", "actor"],
)
def test_bus_binding_exception_starts_repair_lane(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cls: str,
    emit: object,
) -> None:
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER, encoding="utf-8")
    monkeypatch.setenv("ONEX_EXCEPTION_RUNNER", str(runner))
    state = tmp_path / "state"
    assert callable(emit)

    emit(state, 1)
    assert not runner.with_suffix(".argv").exists()
    emit(state, 2)

    records = json.loads(
        (state / "exception-queue" / "exception-queue.mechanize.json").read_text(
            encoding="utf-8"
        )
    )
    record = records[cls]
    assert record["sent"] is True, record
    assert record["detail"] not in ("no-runner", "no-ticket")
    started = runner.with_suffix(".argv").read_text(encoding="utf-8").splitlines()
    assert len(started) == 1
    assert "--ticket OMN-27505" in started[0]
    assert "--repo omnimarket" in started[0]


def test_bus_binding_exception_degraded_class_names_no_repair_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: the self-healing fallback class keeps its row without a ticket and starts nothing."""
    runner = tmp_path / "runner.py"
    runner.write_text(RUNNER, encoding="utf-8")
    monkeypatch.setenv("ONEX_EXCEPTION_RUNNER", str(runner))

    for ordinal in (1, 2):
        recovery.raise_alarm(tmp_path / "state", _decision(f"lane-{ordinal}"))

    assert not runner.with_suffix(".argv").exists()


class _Ledger:
    def __init__(self) -> None:
        self.text = ""

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.text += rows if rows.endswith("\n") else rows + "\n"
        return ModelAppendCommandResult(exit_code=0)

    def read_text(self) -> str:
        return self.text


@pytest.mark.parametrize(
    "req_cell", [" | req=3f1c2a9e-5b7d-4c1e-8a2f-6d4e9b0c7a11", ""], ids=["old", "none"]
)
def test_bus_binding_reappend_drops_request_cell(tmp_path: Path, req_cell: str) -> None:
    rows = (
        f"2026-11-02T02:41:00Z | STATUS | lane=writer-lane{req_cell} | first\n"
        f"2026-11-02T02:41:01Z | STATUS | lane=writer-lane{req_cell} | second\n"
    )
    path = _refused_file(tmp_path, 1, "writer-lane", rows)
    ports = local_guard_ports(tmp_path, env={})
    body = ports.refused_rows(str(path))
    assert body is not None

    appended = ports.append(body)
    assert appended is True

    (queued,) = outbox.outbox_dir(tmp_path).glob("*.json")
    request = ModelWorkLedgerAppendRequest.model_validate_json(
        queued.read_text(encoding="utf-8")
    )
    ledger = _Ledger()
    handler = HandlerWorkLedgerAppendEffect(
        runner=ledger,
        reader=ledger,
        host_name="ledger-host",
        writer_principals=[WRITER],
    )
    receipt = handler.handle(request, writer_principal=WRITER)

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message
    assert "3f1c2a9e" not in ledger.text
    assert ledger.text.count(f"req={request.request_id}") == 2


def test_bus_binding_reappend_drops_request_cell_and_refuses_rows_it_cannot_stamp(
    tmp_path: Path,
) -> None:
    """Rows with no row line cannot carry the cell, so nothing is queued and the case stays open."""
    ports = local_guard_ports(tmp_path, env={})

    appended = ports.append("not a ledger row")
    assert appended is False
    assert not list(outbox.outbox_dir(tmp_path).glob("*.json"))
