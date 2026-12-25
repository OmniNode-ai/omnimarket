"""Golden-chain tests for node_dispatch_worker_execution_effect."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.config.settings import get_settings
from omnimarket.nodes.node_dispatch_worker_execution_effect.handlers import (
    handler_dispatch_worker_execution as handler_module,
)
from omnimarket.nodes.node_dispatch_worker_execution_effect.handlers.handler_dispatch_worker_execution import (
    _DELEGATION_EVENT_TYPE,
    _TOPIC_DELEGATION_REQUEST,
    HandlerDispatchWorkerExecution,
)
from omnimarket.nodes.node_dispatch_worker_execution_effect.models import (
    EnumDispatchWorkerExecutionStatus,
    ModelCompiledDispatchWorker,
    ModelDispatchWorkerExecutionInput,
    ModelDispatchWorkerSpecArtifact,
)

_LANE_TENANT = "6a0c1d33-1d0e-4a3f-9c2f-3b7d2f9a1c04"


@pytest.fixture(autouse=True)
def lane_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lab lane's shape: no ONEX_TENANT_ID, one declared lane-chain tenant."""
    monkeypatch.setattr(get_settings(), "onex_tenant_id", "")
    monkeypatch.setenv("ONEX_LANE_CHAIN_TENANT_IDS", _LANE_TENANT)


def _compiled(*, rejected_reason: str = "") -> ModelCompiledDispatchWorker:
    return ModelCompiledDispatchWorker(
        validated_task_description="[fixer] session-disp-001-omn-9874: Run ticket",
        validated_prompt_template="Run the ticket pipeline for OMN-9874.",
        proposed_agent_spawn_args={
            "name": "session-disp-001-omn-9874",
            "team_name": "Omninode",
            "model": "sonnet",
            "subagent_type": "general-purpose",
        },
        collision_fence_embeds=("omnimarket#415",),
        rejected_reason=rejected_reason,
    )


def _artifact(*, rejected_reason: str = "") -> ModelDispatchWorkerSpecArtifact:
    return ModelDispatchWorkerSpecArtifact(
        session_id="sess-test",
        ticket_id="OMN-9874",
        dispatch_id="disp-001",
        correlation_chain="sess-test.disp-001.OMN-9874",
        compiled_at=datetime.now(tz=UTC),
        dispatch_worker=_compiled(rejected_reason=rejected_reason),
    )


@pytest.mark.unit
def test_executes_loaded_spec_and_writes_receipt(tmp_path: Path) -> None:
    handler = HandlerDispatchWorkerExecution()
    cid = uuid4()
    result = handler.handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=cid,
            artifacts=(_artifact(),),
            receipt_dir=str(tmp_path / "receipts"),
        )
    )

    assert result.total_delegated == 1
    assert result.total_failed == 0
    assert len(result.delegation_payloads) == 1
    payload = result.delegation_payloads[0]
    assert payload.event_type == _DELEGATION_EVENT_TYPE
    assert payload.topic == _TOPIC_DELEGATION_REQUEST
    assert payload.payload["task_type"] == "agent_delegation"
    assert json.loads(str(payload.payload["context_pack"]))["ticket_id"] == "OMN-9874"
    assert payload.payload["prompt"] == "Run the ticket pipeline for OMN-9874."

    outcome = result.outcomes[0]
    assert outcome.status == EnumDispatchWorkerExecutionStatus.DELEGATED
    assert outcome.delegated is True
    receipt_path = Path(outcome.receipt_path)
    assert receipt_path.exists()
    receipt = json.loads(receipt_path.read_text())
    assert receipt["status"] == "delegated"
    assert receipt["delegation_topic"] == _TOPIC_DELEGATION_REQUEST


@pytest.mark.unit
def test_loads_persisted_spec_artifact(tmp_path: Path) -> None:
    artifact_path = tmp_path / "disp-001-omn-9874.json"
    artifact_path.write_text(_artifact().model_dump_json())

    result = HandlerDispatchWorkerExecution().handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=uuid4(),
            artifact_paths=(str(artifact_path),),
            receipt_dir=str(tmp_path / "receipts"),
        )
    )

    assert result.total_delegated == 1
    assert result.outcomes[0].ticket_id == "OMN-9874"


@pytest.mark.unit
def test_retry_skips_existing_receipt(tmp_path: Path) -> None:
    handler = HandlerDispatchWorkerExecution()
    command = ModelDispatchWorkerExecutionInput(
        correlation_id=uuid4(),
        artifacts=(_artifact(),),
        receipt_dir=str(tmp_path / "receipts"),
    )

    first = handler.handle(command)
    second = handler.handle(command)

    assert first.total_delegated == 1
    assert second.total_delegated == 0
    assert second.total_skipped == 1
    assert (
        second.outcomes[0].status == EnumDispatchWorkerExecutionStatus.SKIPPED_DUPLICATE
    )
    assert second.delegation_payloads == ()


@pytest.mark.unit
def test_existing_receipt_skips_before_payload_emission(tmp_path: Path) -> None:
    handler = HandlerDispatchWorkerExecution()
    artifact = _artifact()
    command = ModelDispatchWorkerExecutionInput(
        correlation_id=uuid4(),
        artifacts=(artifact,),
        receipt_dir=str(tmp_path / "receipts"),
    )
    receipt_path = handler._receipt_path(Path(command.receipt_dir), artifact)
    receipt_path.parent.mkdir(parents=True)
    receipt_path.write_text("{}\n")

    result = handler.handle(command)

    assert result.total_delegated == 0
    assert result.total_skipped == 1
    assert (
        result.outcomes[0].status == EnumDispatchWorkerExecutionStatus.SKIPPED_DUPLICATE
    )
    assert result.delegation_payloads == ()


@pytest.mark.unit
def test_rejected_compiled_spec_emits_rejected_outcome(tmp_path: Path) -> None:
    result = HandlerDispatchWorkerExecution().handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=uuid4(),
            artifacts=(_artifact(rejected_reason="worker already active"),),
            receipt_dir=str(tmp_path / "receipts"),
        )
    )

    assert result.total_rejected == 1
    assert result.total_delegated == 0
    assert result.outcomes[0].status == EnumDispatchWorkerExecutionStatus.REJECTED
    assert "worker already active" in result.outcomes[0].error
    assert not (tmp_path / "receipts").exists()


@pytest.mark.unit
def test_dry_run_emits_no_payload_or_receipt(tmp_path: Path) -> None:
    result = HandlerDispatchWorkerExecution().handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=uuid4(),
            artifacts=(_artifact(),),
            receipt_dir=str(tmp_path / "receipts"),
            dry_run=True,
        )
    )

    assert result.total_skipped == 1
    assert result.total_delegated == 0
    assert result.delegation_payloads == ()
    assert result.outcomes[0].status == EnumDispatchWorkerExecutionStatus.DRY_RUN
    assert not (tmp_path / "receipts").exists()


@pytest.mark.unit
def test_duplicate_specs_rejected(tmp_path: Path) -> None:
    artifact = _artifact()
    with pytest.raises(ValueError, match="Duplicate dispatch-worker spec"):
        HandlerDispatchWorkerExecution().handle(
            ModelDispatchWorkerExecutionInput(
                correlation_id=uuid4(),
                artifacts=(artifact, artifact),
                receipt_dir=str(tmp_path / "receipts"),
            )
        )


@pytest.mark.unit
async def test_delegation_payload_is_publishable(
    event_bus: EventBusInmemory, tmp_path: Path
) -> None:
    result = HandlerDispatchWorkerExecution().handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=uuid4(),
            artifacts=(_artifact(),),
            receipt_dir=str(tmp_path / "receipts"),
        )
    )

    await event_bus.start()
    try:
        for payload in result.delegation_payloads:
            await event_bus.publish(
                payload.topic,
                key=None,
                value=json.dumps(payload.payload).encode(),
            )

        history = await event_bus.get_event_history(topic=_TOPIC_DELEGATION_REQUEST)
        assert len(history) == 1
        deserialized = json.loads(history[0].value)
        assert deserialized["task_type"] == "agent_delegation"
        assert json.loads(deserialized["context_pack"])["dispatch_id"] == "disp-001"
    finally:
        await event_bus.close()


@pytest.mark.unit
def test_receipt_dir_derived_from_custom_state_dir(tmp_path: Path) -> None:
    custom_state = tmp_path / "custom_state"
    command = ModelDispatchWorkerExecutionInput(
        correlation_id=uuid4(),
        artifacts=(_artifact(),),
        state_dir=str(custom_state),
    )
    assert command.receipt_dir is None
    assert command.resolved_receipt_dir == f"{custom_state}/dispatch_execution"

    result = HandlerDispatchWorkerExecution().handle(command)
    assert result.total_delegated == 1
    receipt_path = Path(result.outcomes[0].receipt_path)
    assert receipt_path.is_relative_to(custom_state / "dispatch_execution")


@pytest.mark.unit
def test_explicit_receipt_dir_overrides_state_dir(tmp_path: Path) -> None:
    custom_state = tmp_path / "ignored_state"
    explicit_receipts = tmp_path / "explicit_receipts"
    command = ModelDispatchWorkerExecutionInput(
        correlation_id=uuid4(),
        artifacts=(_artifact(),),
        state_dir=str(custom_state),
        receipt_dir=str(explicit_receipts),
    )
    assert command.resolved_receipt_dir == str(explicit_receipts)

    result = HandlerDispatchWorkerExecution().handle(command)
    assert result.total_delegated == 1
    receipt_path = Path(result.outcomes[0].receipt_path)
    assert receipt_path.is_relative_to(explicit_receipts)
    assert not (custom_state / "dispatch_execution").exists()


@pytest.mark.unit
def test_publishes_its_two_declared_topics(tmp_path: Path) -> None:
    contract = yaml.safe_load(
        (Path(handler_module.__file__).parents[1] / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    result = HandlerDispatchWorkerExecution().handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=uuid4(),
            artifacts=(_artifact(),),
            receipt_dir=str(tmp_path / "receipts"),
        )
    )

    sent = {payload.topic for payload in result.delegation_payloads}
    assert sent == {"onex.cmd.omnibase-infra.delegation-request.v1"}
    # The runtime publishes the returned result on the contract's terminal event.
    assert (
        contract["terminal_event"]
        == "onex.evt.omnimarket.dispatch-worker-execution-completed.v1"
    )
    assert set(contract["event_bus"]["publish_topics"]) == sent | {
        contract["terminal_event"]
    }
