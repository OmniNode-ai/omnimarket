# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve host appends a redelivered delegation terminal once."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.errors import ProjectionNotMaterializedError
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolBusMessage,
    event_type_for,
)
from omnimarket.enums.enum_usage_source import EnumUsageSource
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
)
from omnimarket.models.delegation.wire.model_delegate_skill_terminal_projection import (
    ModelDelegateSkillTerminalProjection,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerFile,
    ModelAppendCommandResult,
)
from omnimarket.work_ledger_bus.bus import WorkLedgerAppendHost
from tests.test_omn27387_budget_readings_malformed_command_terminal import (
    RECORDED_PAYLOAD,
)
from tests.unit.nodes.node_projection_delegation.test_boundary_failure_ack_omn27557 import (
    BOUNDARY_FAILURE,
)

pytestmark = pytest.mark.unit


class _Runner:
    def __init__(self, path: Path, *, fail_first: bool = False) -> None:
        self.path = path
        self.calls: list[str] = []
        self.fail_first = fail_first

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.calls.append(rows)
        if self.fail_first and len(self.calls) == 1:
            return ModelAppendCommandResult(exit_code=70, stderr="append unavailable")
        with self.path.open("a") as stream:
            stream.write(rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


def _host(bus: EventBusInmemory, runner: _Runner, path: Path) -> WorkLedgerAppendHost:
    # The serve process attributes mirrored rows to its operator principal.
    return WorkLedgerAppendHost(
        bus,
        HandlerWorkLedgerAppendEffect(
            runner,
            LocalLedgerFile(path),
            "ledger",
            writer_principals=["operator"],
            operator_principal="operator",
        ),
        writer_principals=["operator"],
        operator_principal="operator",
    )


@pytest.mark.parametrize("terminal_kind", ["completed", "failed"])
@pytest.mark.parametrize(
    ("usage_source", "cost_measured"),
    [(None, None), ("measured", True), ("estimated", False), ("unknown", False)],
)
def test_serve_replays_terminal_with_cost_provenance(
    tmp_path: Path,
    terminal_kind: str,
    usage_source: str | None,
    cost_measured: bool | None,
) -> None:
    """Replay the rejected field shape through the serve's subscription.

    The serve log at 2026-10-17 00:00:00,230 reports extra_forbidden for
    metrics.cost_measured=None and attempts.0.usage_source=None. It does not
    include the full payload: reconstruct those exact fields in an otherwise
    valid terminal, then exercise non-null provenance and both terminal topics.
    """

    async def scenario() -> None:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path)
        bus = EventBusInmemory(environment="local", group="delegation-ledger-replay")
        await bus.start()
        host = _host(bus, runner, path)
        failures: list[bytes] = []

        async def record(message: ProtocolBusMessage) -> None:
            failures.append(message.value)

        await bus.subscribe(host.topics.failure, on_message=record, group_id="probe")
        await host.start()
        try:
            topic = host.delegation_topics[0 if terminal_kind == "completed" else 1]
            run = uuid4()
            payload = {
                "status": terminal_kind,
                "correlation_id": str(run),
                "task_type": "document",
                "model_name": "lab-model",
                "caller_lane": "test-lane",
                "metrics": {"cost_usd": 0.0, "cost_measured": cost_measured},
                "attempts": [
                    {
                        "tier": "local",
                        "backend_id": "lab",
                        "model_id": "lab-model",
                        "quality_gate_passed": terminal_kind == "completed",
                        "usage_source": usage_source,
                    }
                ],
            }
            envelope = ModelEventEnvelope[dict[str, object]](
                payload=payload,
                correlation_id=run,
                event_type=event_type_for(topic),
            )
            terminal = ModelDelegateSkillTerminalProjection.from_payload(
                {**payload, "_envelope": envelope.model_dump(mode="json")}
            )
            # Acceptance must retain typed facts, rather than discard the keys.
            expected_source = (
                None if usage_source is None else EnumUsageSource(usage_source)
            )
            assert terminal.attempts[0].usage_source is expected_source
            assert terminal.metrics.cost_measured is cost_measured
            for _ in range(2):
                envelope = envelope.model_copy(update={"envelope_id": uuid4()})
                await bus.publish(
                    topic, str(run).encode(), envelope.model_dump_json().encode()
                )
                await host.drain()
            assert failures == []
            assert len(runner.calls) == 1
            assert path.read_text().count(f"run={run}") == 1
            assert f"outcome={terminal_kind}" in runner.calls[0]
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("terminal_kind", ["completed", "failed"])
def test_delegation_terminal_redelivery_appends_once(
    tmp_path: Path, terminal_kind: str
) -> None:
    async def scenario() -> None:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path)
        bus = EventBusInmemory(environment="local", group="delegation-ledger-test")
        await bus.start()
        host = _host(bus, runner, path)
        await host.start()
        try:
            # Read the subscribed terminal family from the mapper's contract.
            topic = host.delegation_topics[0 if terminal_kind == "completed" else 1]
            run = uuid4()
            envelope = ModelEventEnvelope[dict[str, object]](
                payload={
                    "status": terminal_kind,
                    "correlation_id": str(run),
                    "task_type": "document",
                    "model_name": "lab-model",
                    "caller_lane": "test-lane",
                },
                correlation_id=run,
                event_type=event_type_for(topic),
            )
            for _ in range(2):
                # A redelivery may have a new envelope id; the run is its identity.
                envelope = envelope.model_copy(update={"envelope_id": uuid4()})
                await bus.publish(
                    topic, str(run).encode(), envelope.model_dump_json().encode()
                )
                await host.drain()
            assert len(runner.calls) == 1
            assert path.read_text().count(f"run={run}") == 1
            assert f"outcome={terminal_kind}" in runner.calls[0]
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("fields", "traffic_class"),
    [
        ({}, "unknown"),
        (
            {"request": {"provenance": {"traffic_class": "synthetic"}}},
            "synthetic",
        ),
        (
            {
                "provenance": {"source": "cli", "traffic_class": "organic"},
                "tenant_id": "0b6f9a52-6b1e-4f0e-9a3c-2d7c5e1f8a11",
            },
            "organic",
        ),
        ({"traffic_class": "unclassified"}, "unclassified"),
        ({"provenance": {"traffic_class": "bad | customer_run=true"}}, "unknown"),
    ],
)
async def test_refused_before_dispatch_row(
    tmp_path: Path, fields: dict[str, object], traffic_class: str
) -> None:
    """A refused command has one ledger row even when redelivered, and no customer run."""
    payload = {**RECORDED_PAYLOAD, **fields}
    run = payload["correlation_id"]
    path = tmp_path / "ledger.md"
    path.touch()
    runner = _Runner(path)
    bus = EventBusInmemory(environment="local", group="delegation-ledger-refusal")
    await bus.start()
    host = _host(bus, runner, path)
    await host.start()
    try:
        topic = host.delegation_topics[1]
        for _ in range(2):
            envelope = ModelEventEnvelope[dict[str, object]](
                payload=payload, correlation_id=run, event_type=event_type_for(topic)
            )
            await bus.publish(topic, run.encode(), envelope.model_dump_json().encode())
            await host.drain()
        assert len(runner.calls) == 1
        assert path.read_text().splitlines() == runner.calls
        cells = runner.calls[0].split(" | ")
        assert cells[1] == "STATUS"
        assert f"run={run}" in cells
        assert "outcome=failed" in cells
        assert "reason=refused_before_dispatch" in cells
        assert f"refusal_code={payload['failure_code']}" in cells
        assert "task_type=unreported" in cells
        assert f"traffic_class={traffic_class}" in cells
        assert "customer_run=false" in cells
        assert "customer_run=true" not in cells
        assert not any(cell.startswith("tenant_id=") for cell in cells)
        assert payload["failure_reason"] not in runner.calls[0]
        projection = HandlerProjectionDelegation().handle(
            {**payload, "_event_type": "delegate-skill-failed"}
        )
        assert projection["rows_upserted"] == 0
    finally:
        await host.stop()
        await bus.close()


def _consume_failure(
    failure_class: str, code: str | None, origin: str = RECORDED_PAYLOAD["origin_topic"]
) -> ModelBoundaryFailureTerminal:
    return ModelBoundaryFailureTerminal(
        correlation_id=uuid4(),
        failure_class=failure_class,
        failure_code=code,
        retryable=False,
        failure_reason="private handler detail",
        origin_topic=origin,
    )


@pytest.mark.parametrize(
    "failure",
    [
        pytest.param(
            _consume_failure("RuntimeError", "ONEX_CORE_095_HANDLER_EXECUTION_ERROR"),
            id="handler-crash",
        ),
        pytest.param(_consume_failure("RuntimeError", None), id="no-code"),
        pytest.param(
            _consume_failure(
                "ValueError",
                "ONEX_CORE_345",
                "onex.evt.omnibase-infra.delegation-completed.v1",
            ),
            id="consume-completion",
        ),
        pytest.param(
            _consume_failure(
                "RuntimeError", "ONEX_CORE_095", "onex.intent.platform.runtime-tick.v1"
            ),
            id="consume-tick",
        ),
        pytest.param(BOUNDARY_FAILURE, id="code-only"),
        pytest.param(
            {
                **RECORDED_PAYLOAD,
                "failure_class": "validation_error",
                "failure_code": "ONEX_CORE_095",
            },
            id="validation-error",
        ),
        pytest.param(
            {
                **RECORDED_PAYLOAD,
                "origin_topic": "onex.evt.omnibase-infra.delegation-failed.v1",
            },
            id="malformed-event",
        ),
        pytest.param(
            {
                **RECORDED_PAYLOAD,
                "origin_topic": "onex.cmd.omnibase-infra.delegation-routing-request.v1",
            },
            id="other-command",
        ),
    ],
)
async def test_only_malformed_commands_write_a_refused_before_dispatch_row(
    tmp_path: Path, failure: ModelBoundaryFailureTerminal | dict[str, object]
) -> None:
    """A consume failure keeps its class and leaves the run's row for its terminal."""
    path = tmp_path / "ledger.md"
    path.touch()
    runner = _Runner(path)
    bus = EventBusInmemory(environment="local", group="delegation-ledger-boundary")
    await bus.start()
    host = _host(bus, runner, path)
    failures: list[str] = []

    async def record(message: ProtocolBusMessage) -> None:
        failures.append(json.loads(message.value)["payload"]["error_message"])

    await bus.subscribe(host.topics.failure, on_message=record, group_id="probe")
    await host.start()
    try:
        completed, failed, _traced = host.delegation_topics
        # Reproduce both the stamped consume terminal and the unstamped wire payload.
        if isinstance(failure, ModelBoundaryFailureTerminal):
            payload = failure.model_dump(mode="json")
            payload_type = type(failure).__name__
        else:
            payload = failure
            payload_type = None
        run = UUID(str(payload["correlation_id"]))
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=payload,
            payload_type=payload_type,
            correlation_id=run,
            event_type=event_type_for(failed),
        )
        await bus.publish(
            failed, str(run).encode(), envelope.model_dump_json().encode()
        )
        await host.drain()
        assert runner.calls == []
        assert len(failures) == 1
        for field in ("failure_class", "failure_code"):
            if value := payload.get(field):
                assert str(value) in failures[0]
        assert str(payload["failure_reason"]) not in failures[0]

        result = ModelDelegateSkillCompleted(
            correlation_id=run, task_type="document", quality_gate_passed=True
        )
        terminal = ModelEventEnvelope[dict[str, object]](
            payload=result.model_dump(mode="json"),
            correlation_id=run,
            event_type=event_type_for(completed),
        )
        await bus.publish(
            completed, str(run).encode(), terminal.model_dump_json().encode()
        )
        await host.drain()
        assert len(runner.calls) == 1
        cells = runner.calls[0].split(" | ")
        assert f"run={run}" in cells
        assert "outcome=completed" in cells
        assert "reason=none" in cells
    finally:
        await host.stop()
        await bus.close()


def test_recorded_timeout_reason_survives_the_serve_subscription(
    tmp_path: Path,
) -> None:
    """The recorded 22:01:45 timeout passes through the production adapter."""

    async def scenario() -> None:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path)
        bus = EventBusInmemory(environment="local", group="delegation-reason-replay")
        await bus.start()
        host = _host(bus, runner, path)
        await host.start()
        try:
            topic = host.delegation_topics[1]
            run = "5a98a1bf-2725-497b-aacc-979c729619cc"
            envelope = ModelEventEnvelope[dict[str, object]](
                payload={
                    "correlation_id": run,
                    "status": "timeout",
                    "task_type": "summarization",
                    "caller_lane": "landing-L24770",
                    "terminal_failure_cause": "timeout",
                    "quality_gate_passed": False,
                    "emitted_at": "2026-11-04T22:01:45Z",
                },
                event_type=event_type_for(topic),
            )
            for _ in range(2):
                envelope = envelope.model_copy(update={"envelope_id": uuid4()})
                await bus.publish(
                    topic, run.encode(), envelope.model_dump_json().encode()
                )
                await host.drain()
            assert len(runner.calls) == 1
            cells = runner.calls[0].split(" | ")
            assert "reason=timeout" in cells
            assert "reason_source=terminal_failure_cause" in cells
            assert "outcome=timeout" in cells
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(scenario())


def test_append_failure_reaches_subscription_callback_and_redelivery_recovers(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path, fail_first=True)
        bus = EventBusInmemory(environment="local", group="delegation-ledger-retry")
        await bus.start()
        host = _host(bus, runner, path)
        await host.start()
        try:
            topic = host.delegation_topics[0]
            run = uuid4()
            envelope = ModelEventEnvelope[dict[str, object]](
                payload={
                    "status": "completed",
                    "correlation_id": str(run),
                    "task_type": "document",
                    "model_name": "lab-model",
                },
                event_type=event_type_for(topic),
            )
            message = SimpleNamespace(value=envelope.model_dump_json().encode())
            # Invoke the callback directly: an in-memory bus logs callback
            # exceptions, whereas the Kafka subscription must receive them.
            with pytest.raises(
                ProjectionNotMaterializedError, match="append unavailable"
            ):
                await host._enqueue_delegation(message, delegation_topic=topic)
            assert path.read_text() == "# Ledger\n"
            await host._enqueue_delegation(message, delegation_topic=topic)
            await host._enqueue_delegation(message, delegation_topic=topic)
            assert len(runner.calls) == 2
            assert path.read_text().count(f"run={run}") == 1
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "invalid_kind",
    [
        "missing-time",
        "wrong-topic",
        "refusal-on-completed-topic",
        "missing-task-and-code",
        "malformed",
        "invalid-usage-source",
        "invalid-cost-measured",
    ],
)
def test_invalid_delegation_terminal_is_answered_without_appending(
    tmp_path: Path, invalid_kind: str
) -> None:
    async def scenario() -> None:
        path = tmp_path / "ledger.md"
        path.write_text("# Ledger\n")
        runner = _Runner(path)
        bus = EventBusInmemory(environment="local", group="delegation-ledger-invalid")
        await bus.start()
        host = _host(bus, runner, path)
        failures: list[bytes] = []

        async def record(message: ProtocolBusMessage) -> None:
            failures.append(message.value)

        await bus.subscribe(host.topics.failure, on_message=record, group_id="probe")
        await host.start()
        try:
            topic = host.delegation_topics[0]
            payload: dict[str, object] = {
                "status": "failed" if invalid_kind == "wrong-topic" else "completed",
                "correlation_id": str(uuid4()),
                "task_type": "document",
            }
            if invalid_kind == "refusal-on-completed-topic":
                payload = dict(RECORDED_PAYLOAD)
            elif invalid_kind == "missing-task-and-code":
                topic = host.delegation_topics[1]
                payload = {"status": "failed", "correlation_id": str(uuid4())}
            elif invalid_kind == "invalid-usage-source":
                payload["attempts"] = [
                    {
                        "tier": "local",
                        "backend_id": "lab",
                        "model_id": "lab-model",
                        "quality_gate_passed": True,
                        "usage_source": "not-a-source",
                    }
                ]
            elif invalid_kind == "invalid-cost-measured":
                payload["metrics"] = {"cost_measured": "not-a-boolean"}
            envelope = ModelEventEnvelope[dict[str, object]](
                payload=payload, event_type=event_type_for(topic)
            )
            value = envelope.model_dump_json().encode()
            if invalid_kind == "missing-time":
                value = json.dumps(payload).encode()
            elif invalid_kind == "malformed":
                value = b"not-json"
            await bus.publish(topic, None, value)
            await host.drain()
            assert runner.calls == []
            assert path.read_text() == "# Ledger\n"
            assert len(failures) == 1
            assert (
                "invalid delegation terminal"
                in json.loads(failures[0])["payload"]["error_message"]
            )
        finally:
            await host.stop()
            await bus.close()

    asyncio.run(scenario())
