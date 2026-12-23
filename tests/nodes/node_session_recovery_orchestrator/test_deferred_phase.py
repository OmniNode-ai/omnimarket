# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deferred phase delivers one MSG with the dropped list (OMN-27485)."""

import asyncio
import json
import shlex
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.ledger_row_grammar import row_refusals
from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelHostCapacityAdvertisement,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_session_recovery_orchestrator.config import (
    load_deferred_config,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.adapter_deferred_ports import (
    BusRecoveryMessageSink,
    LabWorkDeferredUnit,
)
from omnimarket.nodes.node_session_recovery_orchestrator.handlers.handler_session_recovery_deferred import (
    HandlerSessionRecoveryDeferred,
)
from omnimarket.nodes.node_session_recovery_orchestrator.models.model_session_recovery_deferred import (
    ModelDeferredConfig,
    ModelSessionRecoveryDeferredRequest,
)
from omnimarket.nodes.node_session_recovery_orchestrator.protocols import (
    ProtocolDeferredUnitRunner,
    ProtocolRecoveryMessageSink,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers import (
    work_ledger_query_replay as replay,
)

LANE = "lane-s"
DROPPED = ("never cut the release on a red dev head", 'reply to the "pilot" | question')


def _request(
    compacted_at: datetime | None = None,
) -> ModelSessionRecoveryDeferredRequest:
    now = datetime.now(UTC)
    return ModelSessionRecoveryDeferredRequest(
        compaction_id="session-1:compact-3",
        session_lane=LANE,
        window_from=now - timedelta(hours=12),
        compacted_at=compacted_at or now,
        repo="OmniNode-ai/omnimarket",
        commit_sha="a" * 40,
        bus_lane="dev",
        unit_model="model-under-test",
    )


class _Runner:
    """Each unit returns its items, raises, or hangs."""

    def __init__(self, outcomes: dict[str, object]) -> None:
        self.outcomes = outcomes

    async def run(
        self,
        name: str,
        brief: str,
        model: str,
        request: ModelSessionRecoveryDeferredRequest,
        timeout_seconds: float,
    ) -> tuple[str, ...]:
        outcome = self.outcomes[name]
        if isinstance(outcome, Exception):
            raise outcome
        if outcome == "hang":
            await asyncio.sleep(3600)
        return cast("tuple[str, ...]", outcome)


class _Ledger:
    """The bus append as the ledger host answers it: grammar-checked, once per request id."""

    def __init__(self) -> None:
        self.rows: dict[uuid.UUID, str] = {}

    async def send(
        self, row: str, *, lane: str, request_id: uuid.UUID, timeout_seconds: float
    ) -> tuple[bool, str]:
        refusals = row_refusals(row)
        if refusals:
            return False, "; ".join(refusals)
        self.rows.setdefault(request_id, row)
        return True, "accepted"

    def inbox(self, lane: str) -> list[str]:
        records = [
            ModelWorkLedgerRowRecord(
                row_id=str(i),
                row_ts=datetime.now(UTC),
                row_type="MSG",
                text=row,
                raw_row=row,
                source="test",
            )
            for i, row in enumerate(self.rows.values())
        ]
        box = replay.inbox(replay.parse_rows(records), lane, datetime.now(UTC))
        by_id = {r.row_id: r.text for r in records}
        return [by_id[entry.row.row_id] for entry in box.entries]


def _handler(
    runner: _Runner, ledger: _Ledger, minutes: float | None = None
) -> HandlerSessionRecoveryDeferred:
    config = load_deferred_config()
    if minutes is not None:
        config = config.model_copy(update={"deliver_within_minutes": minutes})
    services = {
        ProtocolDeferredUnitRunner: runner,
        ProtocolRecoveryMessageSink: ledger,
        ModelDeferredConfig: config,
    }
    container = SimpleNamespace(get_service=services.__getitem__)
    return HandlerSessionRecoveryDeferred(cast(ModelONEXContainer, container))


def test_contract_deliver_within_minutes_is_ten() -> None:
    config = load_deferred_config()
    assert config.deliver_within_minutes == 10
    assert config.units == ("morning_brief_compare", "operator_status")


@pytest.mark.parametrize("minutes", [10, 1])
def test_deferred_phase_delivers_msg(minutes: float) -> None:
    ledger = _Ledger()
    runner = _Runner(
        {"morning_brief_compare": DROPPED, "operator_status": ("omnimarket#1 merged",)}
    )
    handler = _handler(runner, ledger, minutes)
    request = _request()

    result = asyncio.run(handler.handle(request))
    again = asyncio.run(handler.handle(request))

    assert result.delivered, result.detail
    assert result.within_deadline
    assert again.delivered
    inbox = ledger.inbox(LANE)
    assert len(inbox) == 1
    assert "never cut the release on a red dev head" in inbox[0]
    assert "pilot" in inbox[0]
    assert "omnimarket#1 merged" in inbox[0]
    assert "FAILED" not in inbox[0]


@pytest.mark.parametrize("minutes", [10, 1])
def test_deferred_failure_is_named(minutes: float) -> None:
    ledger = _Ledger()
    runner = _Runner(
        {
            "morning_brief_compare": DROPPED,
            "operator_status": RuntimeError("no pool host | APPROVED SCOPE"),
        }
    )
    result = asyncio.run(_handler(runner, ledger, minutes).handle(_request()))

    assert result.delivered, result.detail
    inbox = ledger.inbox(LANE)
    assert len(inbox) == 1
    assert "operator_status FAILED" in inbox[0]
    assert "no pool host" in inbox[0]
    assert "never cut the release" in inbox[0]


def test_deferred_failure_is_named_when_a_unit_overruns_the_deadline() -> None:
    ledger = _Ledger()
    runner = _Runner(
        {"morning_brief_compare": "hang", "operator_status": ("next move",)}
    )
    handler = _handler(runner, ledger, 1)
    # 30 s of the minute is the delivery reserve, so 0.2 s is left for the units.
    request = _request(datetime.now(UTC) - timedelta(seconds=29.8))

    result = asyncio.run(handler.handle(request))

    assert result.delivered
    assert result.within_deadline
    assert "morning_brief_compare FAILED" in ledger.inbox(LANE)[0]
    assert "next move" in ledger.inbox(LANE)[0]


def test_deferred_failure_is_named_when_the_deadline_already_passed() -> None:
    ledger = _Ledger()
    runner = _Runner({"morning_brief_compare": DROPPED, "operator_status": DROPPED})
    request = _request(datetime.now(UTC) - timedelta(hours=1))

    result = asyncio.run(_handler(runner, ledger).handle(request))

    assert result.delivered
    assert not result.within_deadline
    assert "morning_brief_compare FAILED" in ledger.inbox(LANE)[0]
    assert "operator_status FAILED" in ledger.inbox(LANE)[0]


def test_deferred_phase_delivers_msg_refused_append_is_reported() -> None:
    class _Refusing(_Ledger):
        async def send(
            self, row: str, *, lane: str, request_id: uuid.UUID, timeout_seconds: float
        ) -> tuple[bool, str]:
            return False, "ledger append exit 75"

    runner = _Runner({"morning_brief_compare": (), "operator_status": ()})
    result = asyncio.run(_handler(runner, _Refusing()).handle(_request()))

    assert not result.delivered
    assert "exit 75" in result.detail


class _Placement:
    placed = True
    host_name = "h1"

    def describe(self) -> str:
        return "h1"


class _Caller:
    def __init__(self, tail: str, exit_code: int = 0) -> None:
        self.tail, self.exit_code = tail, exit_code
        self.sent: list[ModelLabWorkUnitRequest] = []

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    async def collect(self, window: float) -> list[ModelHostCapacityAdvertisement]:
        return []

    def place(
        self,
        *,
        need_tools: tuple[str, ...] = (),
        only_host: str | None = None,
        repo: str = "",
    ) -> _Placement:
        return _Placement()

    async def dispatch(
        self, request: ModelLabWorkUnitRequest
    ) -> ModelLabWorkUnitReceipt:
        self.sent.append(request)
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host="h1",
            host="h1",
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=self.exit_code,
            output_tail=self.tail,
        )


def test_deferred_phase_delivers_msg_unit_runs_as_lab_work() -> None:
    caller = _Caller('talk\n{"items": ["one", "two"]}\n')
    runner = LabWorkDeferredUnit(caller=caller)

    items = asyncio.run(
        runner.run("operator_status", "brief", "sonnet", _request(), 120.0)
    )

    assert items == ("one", "two")
    (unit,) = caller.sent
    assert unit.argv[2] == "sonnet"
    assert "brief" in unit.argv[3]
    assert 0 < unit.timeout_seconds <= 120


@pytest.mark.parametrize(
    ("tail", "exit_code"), [("no json", 0), ('{"items": []}', 1), ('{"x": 1}', 0)]
)
def test_deferred_failure_is_named_for_a_bad_lab_receipt(
    tail: str, exit_code: int
) -> None:
    runner = LabWorkDeferredUnit(caller=_Caller(tail, exit_code))

    with pytest.raises(RuntimeError, match="operator_status"):
        asyncio.run(runner.run("operator_status", "b", "sonnet", _request(), 60.0))


def test_deferred_phase_delivers_msg_over_the_bus_append_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = tmp_path / "seen.json"
    script = tmp_path / "append.py"
    script.write_text(
        "import json,sys\n"
        f"open({str(seen)!r},'w').write(json.dumps([sys.argv[1:], sys.stdin.read()]))\n"
    )
    monkeypatch.setenv(
        "ONEX_SESSION_RECOVERY_LEDGER_COMMAND",
        f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}",
    )
    request_id = uuid.uuid4()

    ok, detail = asyncio.run(
        BusRecoveryMessageSink().send(
            "row text", lane=LANE, request_id=request_id, timeout_seconds=30.0
        )
    )

    assert ok, detail
    argv, row = json.loads(seen.read_text())
    assert argv[0] == "append"
    assert str(request_id) in argv
    assert row == "row text"
