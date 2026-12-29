"""Unit tests for HandlerOvernight event bus publishing (OMN-8405).

Covers the ``event_bus`` injection seam: phase-start + phase-end envelopes
fire around each non-skipped phase and a single session-complete envelope
fires at end of run. Skipped phases must not emit phase-start/end events.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiokafka
import pytest
import yaml

import omnimarket.nodes.node_overnight.__main__ as main_mod
import omnimarket.nodes.node_overnight.consumer as consumer_mod
import omnimarket.nodes.node_overnight.handlers.handler_overnight as handler_mod
from omnimarket.nodes.node_overnight.handlers.handler_overnight import (
    EnumPhase,
    HandlerOvernight,
    ModelOvernightCommand,
)
from omnimarket.nodes.node_overnight.models.model_overnight_contract import (
    ModelOvernightContract,
    ModelOvernightHaltCondition,
    ModelOvernightPhaseSpec,
)
from omnimarket.topic_namespace import apply_topic_namespace

TOPIC_OVERNIGHT_COMPLETE = "onex.evt.omnimarket.overnight-session-completed.v1"
TOPIC_OVERNIGHT_FAILED = "onex.evt.omnimarket.overnight-session-failed.v1"
TOPIC_OVERNIGHT_PHASE_END = "onex.evt.omnimarket.overnight-phase-completed.v1"
TOPIC_OVERNIGHT_PHASE_START = "onex.evt.omnimarket.overnight-phase-start.v1"
TOPIC_OVERNIGHT_START = "onex.cmd.omnimarket.overnight-start.v1"


class _RecordingBus:
    """Sync event-bus stub that captures (topic, payload_dict) tuples."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, topic: str, payload: bytes) -> None:
        self.calls.append((topic, json.loads(payload.decode())))


def _cmd(**overrides: Any) -> ModelOvernightCommand:
    defaults: dict[str, Any] = {
        "correlation_id": "test-overnight-8405",
        "dry_run": False,
    }
    defaults.update(overrides)
    return ModelOvernightCommand(**defaults)


def test_live_run_keeps_its_messages_for_every_non_skipped_phase() -> None:
    bus = _RecordingBus()
    handler = HandlerOvernight(event_bus=bus)

    handler.handle(_cmd())

    # 5 phases x (start + end) + 1 complete + 1 self-loop requeue = 12 envelopes
    assert len(bus.calls) == 12, [c[0] for c in bus.calls]

    topics = [c[0] for c in bus.calls]
    assert topics.count(TOPIC_OVERNIGHT_PHASE_START) == 5
    assert topics.count(TOPIC_OVERNIGHT_PHASE_END) == 5
    assert topics.count(TOPIC_OVERNIGHT_COMPLETE) == 1
    assert topics.count(TOPIC_OVERNIGHT_START) == 1
    # complete fires before the self-loop requeue
    assert topics[-2] == TOPIC_OVERNIGHT_COMPLETE
    assert topics[-1] == TOPIC_OVERNIGHT_START


def test_phase_start_precedes_phase_end_for_same_phase() -> None:
    bus = _RecordingBus()
    handler = HandlerOvernight(event_bus=bus)

    handler.handle(_cmd())

    # Pair-match: every time a phase-start fires, the very next call for that
    # phase must be its phase-end (skips/reorderings would break this).
    _phase_topics = {TOPIC_OVERNIGHT_PHASE_START, TOPIC_OVERNIGHT_PHASE_END}
    order: list[tuple[str, str]] = [
        (c[0], c[1]["phase"]) for c in bus.calls if c[0] in _phase_topics
    ]
    for i in range(0, len(order), 2):
        start_topic, start_phase = order[i]
        end_topic, end_phase = order[i + 1]
        assert start_topic == TOPIC_OVERNIGHT_PHASE_START
        assert end_topic == TOPIC_OVERNIGHT_PHASE_END
        assert start_phase == end_phase


def test_skipped_phases_emit_no_phase_envelopes() -> None:
    bus = _RecordingBus()
    handler = HandlerOvernight(event_bus=bus)

    handler.handle(
        _cmd(
            skip_nightly_loop=True,
            skip_build_loop=True,
            skip_merge_sweep=True,
        )
    )

    _phase_topics = {TOPIC_OVERNIGHT_PHASE_START, TOPIC_OVERNIGHT_PHASE_END}
    phase_events = [c for c in bus.calls if c[0] in _phase_topics]
    emitted_phases = {c[1]["phase"] for c in phase_events}
    assert EnumPhase.NIGHTLY_LOOP.value not in emitted_phases
    assert EnumPhase.BUILD_LOOP.value not in emitted_phases
    assert EnumPhase.MERGE_SWEEP.value not in emitted_phases
    # ci_watch + platform_readiness still run, so each emits start+end = 4 events
    assert len(phase_events) == 4


def test_phase_end_envelope_carries_phase_status_and_duration() -> None:
    bus = _RecordingBus()
    handler = HandlerOvernight(event_bus=bus)

    handler.handle(
        _cmd(dry_run=False),
        phase_results={
            EnumPhase.NIGHTLY_LOOP: True,
            EnumPhase.BUILD_LOOP: False,
            EnumPhase.MERGE_SWEEP: True,
            EnumPhase.CI_WATCH: True,
            EnumPhase.PLATFORM_READINESS: True,
        },
    )

    end_payloads = {
        c[1]["phase"]: c[1] for c in bus.calls if c[0] == TOPIC_OVERNIGHT_PHASE_END
    }
    assert end_payloads[EnumPhase.NIGHTLY_LOOP.value]["phase_status"] == "success"
    assert end_payloads[EnumPhase.BUILD_LOOP.value]["phase_status"] == "failed"
    assert end_payloads[EnumPhase.BUILD_LOOP.value]["error_message"] is not None

    for payload in end_payloads.values():
        assert "duration_ms" in payload
        assert isinstance(payload["duration_ms"], int)
        assert payload["duration_ms"] >= 0


def test_complete_envelope_records_session_status_and_phase_totals() -> None:
    bus = _RecordingBus()
    handler = HandlerOvernight(event_bus=bus)

    handler.handle(
        _cmd(skip_merge_sweep=True),
    )

    complete_calls = [c for c in bus.calls if c[0] == TOPIC_OVERNIGHT_COMPLETE]
    assert len(complete_calls) == 1
    payload = complete_calls[0][1]
    assert payload["correlation_id"] == "test-overnight-8405"
    assert payload["session_status"] == "completed"
    assert EnumPhase.MERGE_SWEEP.value in payload["phases_skipped"]
    assert EnumPhase.NIGHTLY_LOOP.value in payload["phases_run"]
    assert payload["halt_reason"] is None


def test_event_bus_mock_is_a_noop() -> None:
    from unittest.mock import MagicMock

    handler = HandlerOvernight(
        event_bus=MagicMock(),  # transport-mock-ok: EventPublisher is a Callable type alias, not a Protocol class — spec= cannot be applied
    )

    # Must not raise; must still return a valid result.
    result = handler.handle(_cmd())
    assert result.session_status.value == "completed"


def test_publish_failure_does_not_break_pipeline() -> None:
    def _boom(topic: str, payload: bytes) -> None:
        raise RuntimeError(f"bus down: {topic}")

    handler = HandlerOvernight(event_bus=_boom)

    result = handler.handle(_cmd())
    assert result.session_status.value == "completed"


_FLAG = Path(".onex_state/overseer-active.flag")
_TICK_LOG = Path(".onex_state/overseer-ticks.jsonl")
_OLD_NS = 1_700_000_000_000_000_000


class _Recorders:
    """Stand-ins for every seam through which a run can act."""

    def __init__(self, *, failing: EnumPhase | None = None) -> None:
        self.bus = _RecordingBus()
        self.dispatched: list[EnumPhase] = []
        self.ticks: list[dict[str, Any]] = []
        self.halt_actions: list[str] = []
        self.failing = failing

    def dispatchers(self) -> dict[EnumPhase, Any]:
        def _make(phase: EnumPhase) -> Any:
            def _dispatch(command: Any, contract: Any) -> tuple[bool, str | None]:
                self.dispatched.append(phase)
                if phase == self.failing:
                    return False, "dispatch failed"
                return True, None

            return _dispatch

        return {phase: _make(phase) for phase in EnumPhase}

    def halt_action(self, cond: Any, snapshot: Any) -> bool:
        self.halt_actions.append(cond.condition_id)
        return False


def _scratch_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty home holding somebody else's flag and tick log, with old times."""
    home = tmp_path / "home"
    (home / ".onex_state").mkdir(parents=True)
    (home / _FLAG).write_bytes(b"session_id: somebody-else\n")
    (home / _TICK_LOG).write_bytes(b'{"session_id": "somebody-else"}\n')
    for path in (home / _FLAG, home / _TICK_LOG, home / ".onex_state", home):
        os.utime(path, ns=(_OLD_NS, _OLD_NS))
    monkeypatch.setenv("OMNI_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(home)
    return home


def _snapshot(home: Path) -> dict[str, tuple[bytes | None, int]]:
    return {
        str(path.relative_to(home)): (
            path.read_bytes() if path.is_file() else None,
            path.stat().st_mtime_ns,
        )
        for path in [home, *sorted(home.rglob("*"))]
    }


def _contract(
    *, halt_met: bool = False, unmet_outcome: bool = False, dry_run: bool = False
) -> ModelOvernightContract:
    halt_conditions = ()
    if halt_met:
        halt_conditions = (
            ModelOvernightHaltCondition(
                condition_id="already_met",
                description="met from the first tick",
                check_type="cost_ceiling",
                threshold=0.0,
                on_halt="dispatch_skill",
                skill="invented-skill",
            ),
        )
    return ModelOvernightContract(
        session_id="invented-session",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        dry_run=dry_run,
        halt_conditions=halt_conditions,
        phases=tuple(
            ModelOvernightPhaseSpec(
                phase_name=phase.value,
                required_outcomes=("invented_outcome",)
                if unmet_outcome and phase == EnumPhase.MERGE_SWEEP
                else (),
            )
            for phase in EnumPhase
        ),
    )


def _handler(recorders: _Recorders, home: Path) -> HandlerOvernight:
    return HandlerOvernight(
        dispatchers=recorders.dispatchers(),
        outcome_probe=lambda _name: False,
        tick_emitter=recorders.ticks.append,
        halt_action_handler=recorders.halt_action,
        state_root=home,
        event_bus=recorders.bus,
    )


def test_live_run_keeps_its_messages_flag_log_and_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control for the dry cases: the same recorders see every effect live."""
    home = _scratch_home(tmp_path, monkeypatch)
    recorders = _Recorders()
    flags_seen: list[str] = []
    handler = _handler(recorders, home)
    original_emit = recorders.ticks.append

    def _emit(snapshot: dict[str, Any]) -> None:
        flags_seen.append(yaml.safe_load((home / _FLAG).read_text())["session_id"])
        original_emit(snapshot)

    handler._tick_emitter = _emit

    handler.handle(_cmd(overnight_contract=_contract()), dispatch_phases=True)

    assert recorders.dispatched == list(EnumPhase)
    assert flags_seen == ["invented-session"] * 5
    assert not (home / _FLAG).exists()
    assert len((home / _TICK_LOG).read_text().splitlines()) == 6
    pairs = [TOPIC_OVERNIGHT_PHASE_START, TOPIC_OVERNIGHT_PHASE_END] * 5
    assert [topic for topic, _ in recorders.bus.calls] == [
        *pairs,
        TOPIC_OVERNIGHT_COMPLETE,
        TOPIC_OVERNIGHT_START,
    ]


def test_live_run_keeps_its_messages_and_halt_action(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _scratch_home(tmp_path, monkeypatch)
    recorders = _Recorders()

    _handler(recorders, home).handle(_cmd(overnight_contract=_contract(halt_met=True)))

    assert recorders.halt_actions == ["already_met"]


def test_live_run_keeps_its_messages_beside_a_dry_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry flag alone decides: the same handler sends nothing, then all twelve."""
    home = _scratch_home(tmp_path, monkeypatch)
    recorders = _Recorders()
    handler = _handler(recorders, home)

    handler.handle(_cmd(dry_run=True))

    assert recorders.bus.calls == []

    handler.handle(_cmd())

    assert [topic for topic, _ in recorders.bus.calls] == [
        *([TOPIC_OVERNIGHT_PHASE_START, TOPIC_OVERNIGHT_PHASE_END] * 5),
        TOPIC_OVERNIGHT_COMPLETE,
        TOPIC_OVERNIGHT_START,
    ]


@pytest.mark.parametrize("self_loop", [True, False], ids=["next_start", "one_shot"])
@pytest.mark.parametrize("dispatch", [True, False], ids=["dispatch", "no_dispatch"])
@pytest.mark.parametrize(
    "case",
    [
        "no_contract",
        "no_contract_failing_phase",
        "contract",
        "contract_failing_phase",
        "contract_halt_met",
    ],
)
def test_dry_run_acts_on_nothing(
    case: str,
    dispatch: bool,
    self_loop: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _scratch_home(tmp_path, monkeypatch)
    before = _snapshot(home)
    recorders = _Recorders(
        failing=EnumPhase.MERGE_SWEEP if case == "no_contract_failing_phase" else None
    )
    contract = None
    if case.startswith("contract"):
        contract = _contract(
            halt_met=case == "contract_halt_met",
            unmet_outcome=case == "contract_failing_phase",
        )

    result = _handler(recorders, home).handle(
        _cmd(
            dry_run=True,
            skip_build_loop=True,
            enable_self_loop=self_loop,
            overnight_contract=contract,
        ),
        dispatch_phases=dispatch,
    )

    assert recorders.bus.calls == []
    assert recorders.dispatched == []
    assert recorders.ticks == []
    assert recorders.halt_actions == []
    assert _snapshot(home) == before
    assert result.dry_run is True
    if case == "contract_halt_met":
        assert result.halt_reason is not None
        assert [r.phase for r in result.phase_results] == [EnumPhase.NIGHTLY_LOOP]
    else:
        assert [r.phase for r in result.phase_results] == list(EnumPhase)
        assert result.phases_skipped == [EnumPhase.BUILD_LOOP.value]
    if case == "contract_failing_phase":
        assert result.phases_failed == [EnumPhase.MERGE_SWEEP.value]


@pytest.mark.parametrize("dispatch", [True, False], ids=["dispatch", "no_dispatch"])
@pytest.mark.parametrize("with_contract", [True, False], ids=["contract", "none"])
def test_dry_run_acts_on_nothing_when_interrupted(
    with_contract: bool,
    dispatch: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _scratch_home(tmp_path, monkeypatch)
    before = _snapshot(home)
    recorders = _Recorders()
    handler = _handler(recorders, home)
    settled: list[EnumPhase] = []

    def _interrupt_on_second(phase: EnumPhase, *args: Any) -> tuple[bool, str | None]:
        settled.append(phase)
        if len(settled) == 2:
            raise RuntimeError("interrupted")
        return True, None

    monkeypatch.setattr(handler, "_enforce_phase_timeout", _interrupt_on_second)
    contract = _contract() if with_contract else None

    with pytest.raises(RuntimeError, match="interrupted"):
        handler.handle(
            _cmd(dry_run=True, overnight_contract=contract),
            dispatch_phases=dispatch,
        )

    assert recorders.bus.calls == []
    assert recorders.dispatched == []
    assert recorders.ticks == []
    assert _snapshot(home) == before


def _run_command_line(
    monkeypatch: pytest.MonkeyPatch, *flags: str
) -> tuple[list[str], _Recorders]:
    """Run the command line with a recording publisher factory and dispatchers."""
    built: list[str] = []
    recorders = _Recorders()

    def _factory() -> _RecordingBus:
        built.append("publisher")
        return recorders.bus

    monkeypatch.setattr(main_mod, "_build_kafka_publisher", _factory)
    for phase, dispatcher in recorders.dispatchers().items():
        monkeypatch.setitem(handler_mod._DEFAULT_PHASE_DISPATCHERS, phase, dispatcher)
    monkeypatch.setattr(sys, "argv", ["node_overnight", *flags])
    main_mod.main()
    return built, recorders


@pytest.mark.parametrize("contract_dry", [None, True, False])
def test_dry_command_builds_no_publisher_on_the_command_line(
    contract_dry: bool | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = _scratch_home(tmp_path, monkeypatch)
    flags = ["--dry-run", "--publish-events", "--dispatch-phases"]
    if contract_dry is not None:
        contract_file = tmp_path / "contract.yaml"
        contract_file.write_text(
            yaml.safe_dump(_contract(dry_run=contract_dry).model_dump(mode="json"))
        )
        flags += ["--contract-file", str(contract_file)]
    before = _snapshot(home)

    built, recorders = _run_command_line(monkeypatch, *flags)

    assert built == []
    assert recorders.bus.calls == []
    assert recorders.dispatched == []
    assert _snapshot(home) == before


def test_live_run_keeps_its_messages_from_the_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scratch_home(tmp_path, monkeypatch)

    built, recorders = _run_command_line(monkeypatch, "--publish-events")

    assert built == ["publisher"]
    assert len(recorders.bus.calls) == 12


class _ClosingBus(_RecordingBus):
    def close(self) -> None:
        return None


def _run_consumer_command(
    monkeypatch: pytest.MonkeyPatch, *, dry_run: bool
) -> tuple[list[str], _ClosingBus, _Recorders, dict[str, Any]]:
    built: list[str] = []
    bus = _ClosingBus()
    recorders = _Recorders()

    def _factory() -> _ClosingBus:
        built.append("publisher")
        return bus

    monkeypatch.setattr(consumer_mod, "_build_event_publisher", _factory)
    for phase, dispatcher in recorders.dispatchers().items():
        monkeypatch.setitem(handler_mod._DEFAULT_PHASE_DISPATCHERS, phase, dispatcher)
    payload = consumer_mod._invoke_overnight(
        consumer_mod._parse_command({"dry_run": dry_run})
    )
    return built, bus, recorders, payload


def test_dry_command_builds_no_publisher_in_the_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _scratch_home(tmp_path, monkeypatch)
    before = _snapshot(home)

    built, bus, recorders, payload = _run_consumer_command(monkeypatch, dry_run=True)

    assert built == []
    assert bus.calls == []
    assert recorders.dispatched == []
    assert _snapshot(home) == before
    assert payload["session_status"] == "completed"
    assert payload["phases_run"] == [phase.value for phase in EnumPhase]


def test_live_run_keeps_its_messages_from_the_consumer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scratch_home(tmp_path, monkeypatch)

    built, bus, recorders, _ = _run_consumer_command(monkeypatch, dry_run=False)

    assert built == ["publisher"]
    assert len(bus.calls) == 12
    assert recorders.dispatched == list(EnumPhase)


class _StandInConsumer:
    """Yields the given command values once and records every commit."""

    def __init__(self, values: list[dict[str, Any]]) -> None:
        self.values = values
        self.read = 0
        self.committed: list[int] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def commit(self) -> None:
        self.committed.append(self.read)

    async def __aiter__(self) -> Any:
        for value in self.values:
            self.read += 1
            yield SimpleNamespace(value=value)


class _StandInProducer:
    """Records what the consumer loop itself sends."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    async def send_and_wait(self, topic: str, value: dict[str, Any]) -> None:
        self.sent.append((topic, value))


async def _drive_consumer_loop(
    monkeypatch: pytest.MonkeyPatch,
    values: list[dict[str, Any]],
    *,
    failing: set[str] | None = None,
    halting: set[str] | None = None,
) -> tuple[_StandInConsumer, _StandInProducer]:
    """Run the real consumer loop against stand-ins, with no broker."""
    consumer = _StandInConsumer(values)
    producer = _StandInProducer()
    monkeypatch.setattr(aiokafka, "AIOKafkaConsumer", lambda *_a, **_k: consumer)
    monkeypatch.setattr(aiokafka, "AIOKafkaProducer", lambda *_a, **_k: producer)
    monkeypatch.setattr(consumer_mod, "build_aiokafka_auth_kwargs_from_env", dict)
    monkeypatch.setattr(consumer_mod.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(consumer_mod, "_build_event_publisher", _ClosingBus)
    for phase, dispatcher in _Recorders().dispatchers().items():
        monkeypatch.setitem(handler_mod._DEFAULT_PHASE_DISPATCHERS, phase, dispatcher)
    real_handle = HandlerOvernight.handle

    def _handle(
        self: HandlerOvernight, command: ModelOvernightCommand, **kwargs: Any
    ) -> Any:
        if command.correlation_id in (failing or set()):
            raise RuntimeError(f"invented failure of {command.correlation_id}")
        if command.correlation_id in (halting or set()):
            command = command.model_copy(
                update={"overnight_contract": _contract(halt_met=True)}
            )
        return real_handle(self, command, **kwargs)

    monkeypatch.setattr(HandlerOvernight, "handle", _handle)
    await consumer_mod._run_consumer("stand-in:0", "stand-in-group")
    return consumer, producer


def _command_value(correlation_id: str, **fields: Any) -> dict[str, Any]:
    return {"correlation_id": correlation_id, "enable_self_loop": False, **fields}


def _sent(producer: _StandInProducer) -> list[tuple[str, str]]:
    return [(topic, value["correlation_id"]) for topic, value in producer.sent]


def _dry_run_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if "dry run" in record.getMessage()
    ]


async def test_live_run_keeps_its_messages_at_the_end_of_the_consumer_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: the stand-ins see the end and the failure message of live commands."""
    _scratch_home(tmp_path, monkeypatch)

    consumer, producer = await _drive_consumer_loop(
        monkeypatch,
        [_command_value("live-ok"), _command_value("live-bad", dry_run=False)],
        failing={"live-bad"},
    )

    assert _sent(producer) == [
        (apply_topic_namespace(TOPIC_OVERNIGHT_COMPLETE), "live-ok"),
        (apply_topic_namespace(TOPIC_OVERNIGHT_FAILED), "live-bad"),
    ]
    assert consumer.committed == [1, 2]


@pytest.mark.parametrize("case", ["ends_well", "fails", "halts"])
async def test_dry_run_acts_on_nothing_at_the_end_of_the_consumer_loop(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    home = _scratch_home(tmp_path, monkeypatch)
    before = _snapshot(home)
    caplog.set_level(logging.INFO, logger=consumer_mod.__name__)

    consumer, producer = await _drive_consumer_loop(
        monkeypatch,
        [_command_value("dry-one", dry_run=True)],
        failing={"dry-one"} if case == "fails" else None,
        halting={"dry-one"} if case == "halts" else None,
    )

    assert producer.sent == []
    assert consumer.committed == [1]
    assert _snapshot(home) == before
    [line] = _dry_run_lines(caplog)
    assert "dry-one" in line
    if case == "fails":
        assert "invented failure of dry-one" in line
        assert "failed_at" in line
    else:
        status = "failed" if case == "halts" else "completed"
        assert f"'session_status': '{status}'" in line
        assert "'phases_run'" in line
        assert "'phases_failed'" in line
        assert "'completed_at'" in line


@pytest.mark.parametrize("failing", [False, True], ids=["ends_well", "all_fail"])
async def test_dry_run_acts_on_nothing_between_two_live_commands(
    failing: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scratch_home(tmp_path, monkeypatch)
    ids = ["live-before", "dry-between", "live-after"]

    consumer, producer = await _drive_consumer_loop(
        monkeypatch,
        [
            _command_value("live-before"),
            _command_value("dry-between", dry_run=True),
            _command_value("live-after"),
        ],
        failing=set(ids) if failing else None,
    )

    topic = apply_topic_namespace(
        TOPIC_OVERNIGHT_FAILED if failing else TOPIC_OVERNIGHT_COMPLETE
    )
    assert _sent(producer) == [(topic, "live-before"), (topic, "live-after")]
    assert consumer.committed == [1, 2, 3]
