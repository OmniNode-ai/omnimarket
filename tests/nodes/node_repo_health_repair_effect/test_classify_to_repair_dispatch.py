# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A red pull request with a repo baseline cause runs classify -> repair on the real dispatch path.

The classify and repair contracts are read from disk and wired through
``wire_from_manifest`` (the call the runtime kernel makes) onto an in-memory
bus, so the dispatch engine, event-model materialisation and handler wiring are
the runtime's own. Each command is published as a wire envelope on its declared
command topic; what the nodes publish is read back from their declared event
topics.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.events.repo_health import (
    EnumFailureOrigin,
)
from omnimarket.models.repo_health_intake.model_repo_health_intake import (
    ModelRepoHealthFailureEvidence,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
    HandlerPrLifecycleOrchestrator,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.protocols.protocol_sub_handlers import (
    EnumPrCategory,
    TriageRecord,
)
from omnimarket.nodes.node_repo_health_repair_effect.handlers.handler_repo_health_repair import (
    HandlerRepoHealthRepairEffect,
)
from tests.helpers.pr_merge_round import sweep_container

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lane_intake_gate")]

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_CLASSIFY_CMD = "onex.cmd.omnimarket.repo-health-classify.v1"
_CLASSIFIED_EVT = "onex.evt.omnimarket.repo-health-classified.v1"
_REPAIR_CMD = "onex.cmd.omnimarket.repo-health-repair-start.v1"
_REPAIRED_EVT = "onex.evt.omnimarket.repo-health-repair-emitted.v1"
_SETTLE_SECONDS = 1.0

_BASELINE_PATH = "src/legacy/module.py"


class _RecordingLinear:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []

    def search_issues_by_content_key(self, *, content_key: str) -> str | None:
        del content_key
        return None

    def create_issue(
        self,
        *,
        title: str,
        description: str,
        parent_id: str,
        label_names: Sequence[str] = (),
    ) -> str:
        self.created.append(
            {"title": title, "description": description, "parent_id": parent_id}
        )
        return "OMN-99001"


@pytest.fixture
def linear(monkeypatch: pytest.MonkeyPatch) -> _RecordingLinear:
    client = _RecordingLinear()
    monkeypatch.setattr(
        HandlerRepoHealthRepairEffect, "_get_client", lambda _self: client
    )
    return client


class _Lane:
    """Both nodes wired from their contracts on one in-memory bus."""

    def __init__(self) -> None:
        self.bus = EventBusInmemory(environment="repo-health", group="repo-health")
        self.published: dict[str, list[dict[str, Any]]] = {
            _CLASSIFIED_EVT: [],
            _REPAIRED_EVT: [],
        }

    async def start(self) -> None:
        manifest = discover_contracts_from_paths(
            [
                _NODES / "node_repo_health_classify_compute" / "contract.yaml",
                _NODES / "node_repo_health_repair_effect" / "contract.yaml",
            ]
        )
        assert not manifest.errors, manifest.errors
        await self.bus.start()
        for topic in self.published:
            await self.bus.subscribe(
                topic, on_message=self._collector(topic), group_id=f"probe-{topic}"
            )
        engine = MessageDispatchEngine()
        report = await wire_from_manifest(
            ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
            engine,
            event_bus=self.bus,
            environment="local",
        )
        assert report.total_failed == 0
        assert report.total_wired == 2
        engine.freeze()

    def _collector(self, topic: str) -> Any:
        async def _collect(message: object) -> None:
            raw = bytes(getattr(message, "value", b""))
            self.published[topic].append(json.loads(raw))

        return _collect

    async def send(
        self, topic: str, payload: dict[str, Any], correlation_id: UUID
    ) -> None:
        envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
            payload=payload, correlation_id=correlation_id
        )
        await self.bus.publish(topic, None, envelope.model_dump_json().encode(), None)
        await asyncio.sleep(_SETTLE_SECONDS)

    async def close(self) -> None:
        await self.bus.close()


@pytest_asyncio.fixture
async def lane() -> AsyncIterator[_Lane]:
    wired = _Lane()
    await wired.start()
    yield wired
    await wired.close()


def _classify_command(correlation_id: UUID | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "repo": "OmniNode-ai/omnimarket",
        "pr_number": 1415,
        "branch": "omn-1-red-pr",
        "failing_command": "uv run ruff check src/",
        "exit_code": 1,
        "failing_paths": [_BASELINE_PATH],
        "pr_changed_paths": ["src/feature/new.py"],
        "dev_baseline_paths": [_BASELINE_PATH],
    }
    if correlation_id is not None:
        payload["correlation_id"] = str(correlation_id)
    return payload


def _repair_command(
    classified: dict[str, Any], correlation_id: UUID | None
) -> dict[str, Any]:
    payload: dict[str, Any] = {"classification": classified, "dry_run": False}
    if correlation_id is not None:
        payload["correlation_id"] = str(correlation_id)
    return payload


def _only(events: list[dict[str, Any]]) -> dict[str, Any]:
    assert len(events) == 1, events
    payload = events[0]["payload"]
    assert isinstance(payload, dict)
    return payload


def _wire_correlation(events: list[dict[str, Any]]) -> str:
    return str(events[0]["correlation_id"])


class _RecordingBus:
    """What the orchestrator publishes, as (topic, decoded payload) pairs."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def publish(self, *, topic: str, key: object, value: bytes) -> None:
        del key
        self.published.append((topic, json.loads(value)))


def _red_pr() -> TriageRecord:
    """A red pull request whose failure the upstream classifier put at repo_baseline."""
    return TriageRecord(
        pr_number=1415,
        repo="OmniNode-ai/omnimarket",
        category=EnumPrCategory.RED,
        failed_check_names=("lint",),
        block_reason="lint fails on a path that is red on the dev baseline",
        validation_failure_origin=EnumFailureOrigin.REPO_BASELINE,
        failure_evidence=ModelRepoHealthFailureEvidence(
            branch="omn-1-red-pr",
            failing_command="uv run ruff check src/",
            exit_code=1,
            failing_paths=(_BASELINE_PATH,),
            pr_changed_paths=("src/feature/new.py",),
            dev_baseline_paths=(_BASELINE_PATH,),
        ),
    )


async def _classify_then_repair(
    lane: _Lane, correlation_id: UUID, pr: TriageRecord | None = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run the commands the orchestrator publishes for a red PR through both nodes."""
    bus = _RecordingBus()
    orchestrator = HandlerPrLifecycleOrchestrator(
        event_bus=bus, container=sweep_container()
    )
    await orchestrator._publish_repo_health_fanout((pr or _red_pr(),), correlation_id)
    assert [topic for topic, _ in bus.published] == [_CLASSIFY_CMD, _REPAIR_CMD]
    for topic, payload in bus.published:
        await lane.send(topic, payload, correlation_id)
    return _only(lane.published[_CLASSIFIED_EVT]), _only(lane.published[_REPAIRED_EVT])


@pytest.mark.asyncio
async def test_classify_to_repair_dispatch(
    lane: _Lane, linear: _RecordingLinear
) -> None:
    correlation_id = uuid4()

    classified, repaired = await _classify_then_repair(lane, correlation_id)

    assert classified["origin"] == "repo_baseline"
    assert classified["matched_paths"] == [_BASELINE_PATH]
    assert repaired["ticket_created"] is True
    assert repaired["repair_ticket_ref"] == "OMN-99001"
    assert repaired["failing_command"] == "uv run ruff check src/"
    assert len(linear.created) == 1
    assert _BASELINE_PATH in linear.created[0]["description"]


@pytest.mark.asyncio
async def test_classify_to_repair_dispatch_correlation_ids_required(
    lane: _Lane, linear: _RecordingLinear
) -> None:
    correlation_id = uuid4()

    classified, repaired = await _classify_then_repair(lane, correlation_id)

    wanted = str(correlation_id)
    assert classified["correlation_id"] == wanted
    assert repaired["correlation_id"] == wanted
    assert _wire_correlation(lane.published[_CLASSIFIED_EVT]) == wanted
    assert _wire_correlation(lane.published[_REPAIRED_EVT]) == wanted
    assert len(linear.created) == 1


@pytest.mark.asyncio
async def test_classify_to_repair_dispatch_without_failure_evidence_is_refused_by_name(
    lane: _Lane, linear: _RecordingLinear
) -> None:
    correlation_id = uuid4()
    bare = _red_pr().model_copy(update={"failure_evidence": None})

    classified, repaired = await _classify_then_repair(lane, correlation_id, bare)

    assert classified["outcome"] == "refused"
    assert classified["missing_fields"] == ["branch", "failing_command", "exit_code"]
    assert repaired["outcome"] == "refused"
    assert repaired["missing_fields"] == ["classification"]
    assert linear.created == []


@pytest.mark.asyncio
async def test_correlation_ids_required_classify(
    lane: _Lane, linear: _RecordingLinear
) -> None:
    await lane.send(_CLASSIFY_CMD, _classify_command(None), uuid4())

    refused = _only(lane.published[_CLASSIFIED_EVT])
    assert refused["outcome"] == "refused"
    assert refused["missing_fields"] == ["correlation_id"]
    assert "origin" not in refused


@pytest.mark.asyncio
async def test_correlation_ids_required_repair(
    lane: _Lane, linear: _RecordingLinear
) -> None:
    correlation_id = uuid4()
    await lane.send(_CLASSIFY_CMD, _classify_command(correlation_id), correlation_id)
    classified = _only(lane.published[_CLASSIFIED_EVT])

    await lane.send(_REPAIR_CMD, _repair_command(classified, None), uuid4())

    refused = _only(lane.published[_REPAIRED_EVT])
    assert refused["outcome"] == "refused"
    assert refused["missing_fields"] == ["correlation_id"]
    assert linear.created == []


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["branch", "failing_command", "exit_code"])
async def test_typed_refusal_classify_missing_field(
    lane: _Lane, linear: _RecordingLinear, missing: str
) -> None:
    correlation_id = uuid4()
    payload = _classify_command(correlation_id)
    del payload[missing]

    await lane.send(_CLASSIFY_CMD, payload, correlation_id)

    refused = _only(lane.published[_CLASSIFIED_EVT])
    assert refused["outcome"] == "refused"
    assert refused["stage"] == "classify"
    assert refused["missing_fields"] == [missing]
    assert refused["correlation_id"] == str(correlation_id)
    assert "failure_class" not in refused


@pytest.mark.asyncio
async def test_typed_refusal_repair_missing_classification(
    lane: _Lane, linear: _RecordingLinear
) -> None:
    correlation_id = uuid4()

    await lane.send(
        _REPAIR_CMD, {"correlation_id": str(correlation_id)}, correlation_id
    )

    refused = _only(lane.published[_REPAIRED_EVT])
    assert refused["outcome"] == "refused"
    assert refused["stage"] == "repair"
    assert refused["missing_fields"] == ["classification"]
    assert refused["correlation_id"] == str(correlation_id)
    assert "failure_class" not in refused
    assert linear.created == []
