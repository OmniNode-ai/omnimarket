# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Classify then repair on the runtime's own wiring and dispatch, on an in-memory bus.

Exemplar: tests/nodes/node_dev_signed_in_read_effect/test_runtime_route.py.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.events.repo_health import (
    EnumFailureOrigin,
    ModelRepoHealthFailureEnvelope,
)
from omnimarket.nodes.node_repo_health_repair_effect.handlers import (
    handler_repo_health_repair,
)
from omnimarket.nodes.node_repo_health_repair_effect.models.model_repair_command import (
    ModelRepoHealthRepairCommand,
)

pytestmark = pytest.mark.usefixtures("lane_intake_gate")

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"
_CLASSIFY_CONTRACT = _NODES / "node_repo_health_classify_compute" / "contract.yaml"
_REPAIR_CONTRACT = _NODES / "node_repo_health_repair_effect" / "contract.yaml"
_CLASSIFY_CMD = "onex.cmd.omnimarket.repo-health-classify.v1"
_CLASSIFIED_EVT = "onex.evt.omnimarket.repo-health-classified.v1"
_REPAIR_CMD = "onex.cmd.omnimarket.repo-health-repair-start.v1"
_REPAIR_EVT = "onex.evt.omnimarket.repo-health-repair-emitted.v1"
_CID = UUID("00000000-0000-4000-a000-000000027777")


class _Linear:
    def __init__(self) -> None:
        self.created: list[str] = []

    def search_issues_by_content_key(self, *, content_key: str) -> str | None:
        return None

    def create_issue(
        self,
        *,
        title: str,
        description: str,
        parent_id: str,
        label_names: Sequence[str] = (),
    ) -> str:
        self.created.append(title)
        return "OMN-99002"


def _red_pr() -> dict[str, Any]:
    """A red PR whose failing path is on the dev baseline and outside its changed set."""
    return ModelRepoHealthFailureEnvelope(
        correlation_id=_CID,
        repo="OmniNode-ai/omnimarket",
        pr_number=8105,
        branch="omn-27777-chain",
        failing_command="pre-commit run --all-files",
        exit_code=1,
        failing_paths=("src/omnimarket/legacy.py",),
        pr_changed_paths=("README.md",),
        dev_baseline_paths=("src/omnimarket/legacy.py",),
    ).model_dump(mode="json")


async def _wire(bus: EventBusInmemory, contract: Path) -> None:
    manifest = discover_contracts_from_paths([contract])
    assert manifest.total_errors == 0, manifest.errors
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        manifest, engine, event_bus=bus, environment="test"
    )
    assert report.total_failed == 0
    assert report.total_wired == 1
    engine.freeze()


async def _send(bus: EventBusInmemory, topic: str, payload: dict[str, Any]) -> None:
    envelope = ModelEventEnvelope[object](payload=payload, correlation_id=uuid4())
    await bus.publish(topic, None, envelope.model_dump_json().encode(), None)


async def _read(bus: EventBusInmemory, topic: str) -> list[dict[str, Any]]:
    for _ in range(100):
        history = await bus.get_event_history(topic=topic)
        if history:
            break
        await asyncio.sleep(0.02)
    history = await bus.get_event_history(topic=topic)
    out: list[dict[str, Any]] = [json.loads(m.value)["payload"] for m in history]
    return out


async def test_classify_to_repair_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    linear = _Linear()
    monkeypatch.setattr(
        handler_repo_health_repair.HandlerRepoHealthRepairEffect,
        "_get_client",
        lambda _self: linear,
    )
    bus = EventBusInmemory(environment="test", group="repo-health")
    await bus.start()
    await _wire(bus, _CLASSIFY_CONTRACT)
    await _wire(bus, _REPAIR_CONTRACT)

    await _send(bus, _CLASSIFY_CMD, _red_pr())
    (classified,) = await _read(bus, _CLASSIFIED_EVT)
    assert classified["origin"] == EnumFailureOrigin.REPO_BASELINE.value
    assert "failure_class" not in classified
    assert classified["correlation_id"] == str(_CID)

    command = ModelRepoHealthRepairCommand.model_validate(
        {"correlation_id": _CID, "classification": classified}
    )
    await _send(bus, _REPAIR_CMD, command.model_dump(mode="json"))
    (emitted,) = await _read(bus, _REPAIR_EVT)
    assert emitted["correlation_id"] == str(_CID)
    assert emitted["ticket_created"] is True
    assert emitted["repair_ticket_ref"] == "OMN-99002"
    assert len(linear.created) == 1


@pytest.mark.parametrize("missing", ["branch", "failing_command", "exit_code"])
async def test_classify_missing_field_gets_typed_refusal(missing: str) -> None:
    """typed_refusal: a short classify command is refused with a typed event, not handler_error."""
    bus = EventBusInmemory(environment="test", group="repo-health")
    await bus.start()
    await _wire(bus, _CLASSIFY_CONTRACT)
    payload = _red_pr()
    del payload[missing]

    await _send(bus, _CLASSIFY_CMD, payload)
    (refusal,) = await _read(bus, _CLASSIFIED_EVT)

    assert refusal["reason"] == "missing_required_fields"
    assert refusal["missing_fields"] == [missing]
    assert refusal["correlation_id"] == str(_CID)
    assert "failure_class" not in refusal
    assert "origin" not in refusal


async def test_repair_missing_classification_gets_typed_refusal() -> None:
    """typed_refusal: a repair command with no classification is refused, no_dispatcher is gone."""
    bus = EventBusInmemory(environment="test", group="repo-health")
    await bus.start()
    await _wire(bus, _REPAIR_CONTRACT)

    await _send(bus, _REPAIR_CMD, {"correlation_id": str(_CID)})
    (refusal,) = await _read(bus, _REPAIR_EVT)

    assert refusal["reason"] == "missing_required_fields"
    assert refusal["missing_fields"] == ["classification"]
    assert "failure_class" not in refusal


def _drop_classify(payload: dict[str, Any]) -> dict[str, Any]:
    del payload["correlation_id"]
    return payload


@pytest.mark.parametrize(
    "site", ["classify_command", "repair_command", "classification"]
)
async def test_correlation_ids_required(
    site: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dropping a correlation id at any hop stops the chain: no repair task is emitted."""
    linear = _Linear()
    monkeypatch.setattr(
        handler_repo_health_repair.HandlerRepoHealthRepairEffect,
        "_get_client",
        lambda _self: linear,
    )
    bus = EventBusInmemory(environment="test", group="repo-health")
    await bus.start()
    await _wire(bus, _CLASSIFY_CONTRACT)
    await _wire(bus, _REPAIR_CONTRACT)

    if site == "classify_command":
        await _send(bus, _CLASSIFY_CMD, _drop_classify(_red_pr()))
        (out,) = await _read(bus, _CLASSIFIED_EVT)
        assert "origin" not in out
        return

    await _send(bus, _CLASSIFY_CMD, _red_pr())
    (classified,) = await _read(bus, _CLASSIFIED_EVT)
    command: dict[str, Any] = {
        "correlation_id": str(_CID),
        "classification": classified,
    }
    if site == "repair_command":
        del command["correlation_id"]
    else:
        command["classification"] = {
            k: v for k, v in classified.items() if k != "correlation_id"
        }
    await _send(bus, _REPAIR_CMD, command)
    (out,) = await _read(bus, _REPAIR_EVT)
    assert "repair_ticket_ref" not in out
    assert linear.created == []
