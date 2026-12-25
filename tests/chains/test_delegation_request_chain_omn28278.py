# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repair request reaches the delegation coordinator, and its answer decides the run (OMN-28278).

The topic and the reply topics are read from the coordinator's contract. The bus, the
request-response wiring and the settings store are faked; the two senders run through their
real handlers. The fake wiring publishes what it is given on the recording bus, so the topic
and body asserted here are what left the sender.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_core.models.delegation.wire import ModelDelegationRequest
from omnibase_infra.enums import EnumInfraTransportType
from omnibase_infra.errors import InfraTimeoutError, ModelTimeoutErrorContext
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.runtime import request_response_wiring

import omnimarket.nodes.node_delegation_orchestrator as coordinator_pkg
from omnimarket.config.settings import get_settings
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.nodes.node_dispatch_worker_execution_effect import (
    ModelCompiledDispatchWorker,
    ModelDispatchWorkerExecutionInput,
    ModelDispatchWorkerSpecArtifact,
)
from omnimarket.nodes.node_dispatch_worker_execution_effect.handlers.handler_dispatch_worker_execution import (
    HandlerDispatchWorkerExecution,
)
from omnimarket.nodes.node_pr_polish.handlers.handler_pr_polish import HandlerPrPolish
from omnimarket.nodes.node_pr_polish.models.model_pr_polish_completed_event import (
    ModelPrPolishCompletedEvent,
)
from omnimarket.nodes.node_pr_polish.models.model_pr_polish_start_command import (
    ModelPrPolishStartCommand,
)
from omnimarket.nodes.node_pr_polish.models.model_pr_polish_state import (
    EnumPrPolishPhase,
)

WAIT_KEY = "delegation_answer_wait_seconds"
WAIT_SECONDS = 7

Reply = Callable[[dict[str, Any]], dict[str, Any]]
_LANE_TENANT = "6a0c1d33-1d0e-4a3f-9c2f-3b7d2f9a1c04"


@pytest.fixture(autouse=True)
def lane_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lab lane's shape: no ONEX_TENANT_ID, one declared lane-chain tenant."""
    monkeypatch.setattr(get_settings(), "onex_tenant_id", "")
    monkeypatch.setenv("ONEX_LANE_CHAIN_TENANT_IDS", _LANE_TENANT)


def _coordinator_contract() -> dict[str, Any]:
    path = Path(coordinator_pkg.__file__).parent / "contract.yaml"
    loaded: dict[str, Any] = yaml.safe_load(path.read_text())
    return loaded


def _coordinator_topic(kind: str, suffix: str) -> str:
    topics = _coordinator_contract()["event_bus"][kind]
    matches = [t for t in topics if t.endswith(suffix)]
    assert len(matches) == 1, matches
    return str(matches[0])


def _request_topic() -> str:
    return _coordinator_topic("subscribe_topics", ".delegation-request.v1")


def _completed(payload: dict[str, Any], **fields: object) -> dict[str, Any]:
    return {
        "payload": {
            "correlation_id": payload["correlation_id"],
            "content": "pushed a fix",
            **fields,
        }
    }


def _raises(error: Exception) -> Reply:
    def reply(_payload: dict[str, Any]) -> dict[str, Any]:
        raise error

    return reply


class _Bus:
    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: object = None
    ) -> None:
        self.published.append((topic, json.loads(value)))

    def bodies(self) -> list[dict[str, Any]]:
        """Each sent request, out of its envelope when it travelled in one."""
        return [message.get("payload", message) for _, message in self.published]


class _Lane:
    """The sender's surroundings: broker, request-response wiring and settings store."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.bus = _Bus()
        self.reply: Reply = _completed
        self.document: dict[str, object] | None = {WAIT_KEY: WAIT_SECONDS}
        self.store_error: Exception | None = None
        self.waits: list[int | None] = []
        self.instances: list[Any] = []
        self.cleanups = 0
        lane = self

        class Wiring:
            def __init__(self, event_bus: _Bus, **_kwargs: object) -> None:
                self._bus = event_bus
                self._topics: dict[str, str] = {}

            async def wire_request_response(self, config: Any) -> None:
                for instance in config.instances:
                    lane.instances.append(instance)
                    self._topics[instance.name] = instance.request_topic

            async def send_request(
                self,
                instance_name: str,
                payload: dict[str, object],
                timeout_seconds: int | None = None,
            ) -> dict[str, Any]:
                lane.waits.append(timeout_seconds)
                await self._bus.publish(
                    self._topics[instance_name], None, json.dumps(payload).encode()
                )
                return lane.reply(dict(payload))

            async def cleanup(self) -> None:
                lane.cleanups += 1

        class Store:
            async def read_current(self, _overlay_id: str) -> dict[str, object] | None:
                if lane.store_error is not None:
                    raise lane.store_error
                if lane.document is None:
                    return None
                return {"document": lane.document}

        monkeypatch.setattr(EventBusKafka, "default", lambda *_args: self.bus)
        monkeypatch.setattr(request_response_wiring, "RequestResponseWiring", Wiring)
        monkeypatch.setattr(
            customer_path_settings,
            "declared_store_from_inputs",
            lambda *_args: Store(),
        )
        monkeypatch.setenv("ONEX_ENVIRONMENT", "dev")
        monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", "broker.example.test:9092")
        monkeypatch.delenv("ONEX_PR_POLISH_DISABLE_DELEGATION_PUBLISH", raising=False)


@pytest.fixture
def lane(monkeypatch: pytest.MonkeyPatch) -> _Lane:
    return _Lane(monkeypatch)


def _polish(
    tmp_path: Path,
    *,
    correlation_id: UUID | None = None,
    pr_number: int = 1,
    dry_run: bool = False,
) -> ModelPrPolishCompletedEvent:
    return HandlerPrPolish().handle(
        ModelPrPolishStartCommand(
            correlation_id=correlation_id or uuid4(),
            repo="OmniNode-ai/omnimarket",
            pr_number=pr_number,
            ticket_id="OMN-28278",
            run_dir=str(tmp_path / f"run-{pr_number}"),
            dry_run=dry_run,
            requested_at=datetime.now(tz=UTC),
        )
    )


def _spec(dispatch_id: str) -> ModelDispatchWorkerSpecArtifact:
    return ModelDispatchWorkerSpecArtifact(
        session_id="sess-chain",
        ticket_id="OMN-28278",
        dispatch_id=dispatch_id,
        correlation_chain=f"sess-chain.{dispatch_id}.OMN-28278",
        compiled_at=datetime.now(tz=UTC),
        dispatch_worker=ModelCompiledDispatchWorker(
            validated_task_description="[fixer] repair the pull request",
            validated_prompt_template="Repair the pull request.",
            proposed_agent_spawn_args={
                "name": "fixer",
                "team_name": "omnimarket",
                "model": "sonnet",
                "subagent_type": "general-purpose",
            },
            collision_fence_embeds=("omnimarket#415",),
        ),
    )


def test_delegation_request_reaches_coordinator_from_dispatch_worker(
    tmp_path: Path,
) -> None:
    command_id = uuid4()
    result = HandlerDispatchWorkerExecution().handle(
        ModelDispatchWorkerExecutionInput(
            correlation_id=command_id,
            artifacts=(_spec("disp-1"), _spec("disp-2")),
            receipt_dir=str(tmp_path / "receipts"),
        )
    )

    sent_ids = []
    for payload in result.delegation_payloads:
        assert payload.topic == _request_topic()
        request = ModelDelegationRequest.model_validate(payload.payload)
        assert request.task_type == "agent_delegation"
        assert request.prompt == "Repair the pull request."
        assert request.source_session_id == "sess-chain"
        assert json.loads(request.context_pack)["collision_fences"] == [
            "omnimarket#415"
        ]
        assert request.correlation_id == payload.correlation_id
        assert payload.payload["tenant_id"] == _LANE_TENANT
        sent_ids.append(request.correlation_id)
    assert len(set(sent_ids)) == 2
    assert command_id not in sent_ids


def test_delegation_request_reaches_coordinator_from_pr_polish(
    lane: _Lane, tmp_path: Path
) -> None:
    command_id = uuid4()
    _polish(tmp_path, correlation_id=command_id, pr_number=1)
    _polish(tmp_path, correlation_id=command_id, pr_number=2)

    assert [topic for topic, _ in lane.bus.published] == [_request_topic()] * 2
    sent_ids = [
        ModelDelegationRequest.model_validate(body).correlation_id
        for body in lane.bus.bodies()
    ]
    assert len(set(sent_ids)) == 2
    assert command_id not in sent_ids
    assert {body["tenant_id"] for body in lane.bus.bodies()} == {_LANE_TENANT}
    # The reply topics are the coordinator's own terminals.
    reply_topics = lane.instances[0].reply_topics
    assert reply_topics.completed == _coordinator_topic(
        "publish_topics", ".delegation-completed.v1"
    )
    assert reply_topics.failed == _coordinator_topic(
        "publish_topics", ".delegation-failed.v1"
    )


def test_delegation_request_answer_completed_ends_done(
    lane: _Lane, tmp_path: Path
) -> None:
    completed = _polish(tmp_path)

    assert completed.error_message is None
    assert completed.final_phase == EnumPrPolishPhase.DONE
    assert completed.delegation_publish_status == "answered:1"
    assert completed.repair_workers_dispatched == 1
    assert lane.waits == [WAIT_SECONDS]
    assert lane.cleanups == 1


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        pytest.param(
            _raises(RuntimeError("Request failed: no backend for agent_delegation")),
            "no backend for agent_delegation",
            id="failed-terminal",
        ),
        pytest.param(
            _raises(
                InfraTimeoutError(
                    "no response received",
                    context=ModelTimeoutErrorContext(
                        transport_type=EnumInfraTransportType.KAFKA,
                        operation="send_request",
                    ),
                )
            ),
            "no response received",
            id="no-answer",
        ),
        pytest.param(
            lambda payload: _completed(payload, correlation_id=str(uuid4())),
            "correlation does not match",
            id="another-id",
        ),
        pytest.param(
            lambda payload: _completed(payload, content="  "),
            "no content",
            id="empty-answer",
        ),
        pytest.param(
            lambda payload: _completed(payload, failure_reason="quality gate failed"),
            "quality gate failed",
            id="answer-with-failure-reason",
        ),
    ],
)
def test_delegation_request_answer_that_is_not_completed_ends_failed(
    lane: _Lane, tmp_path: Path, reply: Reply, reason: str
) -> None:
    lane.reply = reply

    completed = _polish(tmp_path)

    assert completed.final_phase == EnumPrPolishPhase.FAILED
    assert reason in (completed.error_message or "")
    assert reason in (completed.delegation_publish_status or "")
    assert completed.repair_workers_dispatched == 1
    result = json.loads((tmp_path / "run-1" / "result.json").read_text())
    assert result["final_state"] == "FAILED"


@pytest.mark.parametrize(
    "setting",
    [
        pytest.param({"document": None}, id="no-record"),
        pytest.param({"document": {}}, id="no-key"),
        pytest.param(
            {"store_error": ConnectionError("store down")}, id="store-unanswered"
        ),
    ],
)
def test_delegation_request_answer_unset_wait_sends_nothing_and_fails(
    lane: _Lane, tmp_path: Path, setting: dict[str, Any]
) -> None:
    for name, value in setting.items():
        setattr(lane, name, value)

    completed = _polish(tmp_path)

    assert completed.final_phase == EnumPrPolishPhase.FAILED
    assert WAIT_KEY in (completed.error_message or "")
    assert completed.repair_workers_dispatched == 0
    assert lane.bus.published == []


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("ONEX_ENVIRONMENT", None),
        ("KAFKA_BOOTSTRAP_SERVERS", None),
        ("ONEX_LANE_CHAIN_TENANT_IDS", None),
        ("ONEX_PR_POLISH_DISABLE_DELEGATION_PUBLISH", "1"),
    ],
)
def test_delegation_request_answer_unsendable_request_fails_naming_it(
    lane: _Lane,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    value: str | None,
) -> None:
    if value is None:
        monkeypatch.delenv(variable, raising=False)
    else:
        monkeypatch.setenv(variable, value)

    completed = _polish(tmp_path)

    assert completed.final_phase == EnumPrPolishPhase.FAILED
    assert variable in (completed.error_message or "")
    assert lane.bus.published == []


def test_delegation_request_answer_dry_run_sends_nothing(
    lane: _Lane, tmp_path: Path
) -> None:
    completed = _polish(tmp_path, dry_run=True)

    assert completed.final_phase == EnumPrPolishPhase.DONE
    assert completed.delegation_publish_status == "skipped_no_payloads"
    assert lane.bus.published == []
