# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The flush runs on every dev build: the contract declares the rebuild-completed trigger and the handler obeys its lane gate."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_tenant_outbox_flush_effect.handlers.handler_tenant_outbox_flush import (
    HandlerTenantOutboxFlush,
    HandlerTenantOutboxFlushOnBuild,
    build_trigger_from_contract,
)
from omnimarket.nodes.node_tenant_outbox_flush_effect.models.model_tenant_outbox_flush import (
    EnumTenantOutboxFlushOutcome,
    ModelOutboxRow,
    ModelRebuildCompletedObserved,
)
from tests.nodes.node_tenant_outbox_flush_effect.test_flush_handler import (
    FakeBus,
    FakeStore,
    _envelope,
)

pytestmark = pytest.mark.unit

REBUILD = "onex.evt.deploy.rebuild-completed.v1"
SHA = "c013f3773fda4320ddf8d487bb9c583dc62e0bfb"


def _contract() -> dict[str, Any]:
    text = (
        resources.files("omnimarket.nodes.node_tenant_outbox_flush_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def _rows(n: int) -> Sequence[ModelOutboxRow]:
    return [
        ModelOutboxRow(row_id=str(i), envelope=_envelope(f"t{i}")) for i in range(n)
    ]


def _on_build(store: FakeStore, bus: FakeBus) -> HandlerTenantOutboxFlushOnBuild:
    return HandlerTenantOutboxFlushOnBuild(
        HandlerTenantOutboxFlush(store, bus, topic="test.tenant.events")
    )


def _event(lane: str = "dev", status: str = "success", sha: str = SHA) -> Any:
    return ModelRebuildCompletedObserved.model_validate(
        {"git_sha": sha, "runtime_lane": lane, "status": status}
    )


def test_contract_declares_the_build_trigger_and_routes_it() -> None:
    c = _contract()
    trigger = c["build_trigger"]
    assert trigger["topic"] == REBUILD
    assert trigger["lane"] == "dev"
    assert REBUILD in c["event_bus"]["subscribe_topics"]
    routed = [h for h in c["handler_routing"]["handlers"] if h["topic"] == REBUILD]
    assert len(routed) == 1
    assert routed[0]["handler"]["name"] == "HandlerTenantOutboxFlushOnBuild"
    assert build_trigger_from_contract().lane == "dev"


def test_a_dev_build_flushes_every_pending_row() -> None:
    store, bus = FakeStore(_rows(3)), FakeBus()
    result = asyncio.run(_on_build(store, bus).handle(_event()))
    assert result.outcome is EnumTenantOutboxFlushOutcome.FLUSHED
    assert result.published == 3
    assert len(store.published) == 3


def test_known_bad_a_build_of_another_lane_flushes_nothing() -> None:
    store, bus = FakeStore(_rows(3)), FakeBus()
    result = asyncio.run(_on_build(store, bus).handle(_event(lane="prod")))
    assert result.outcome is EnumTenantOutboxFlushOutcome.NOTHING_TO_FLUSH
    assert "not the dev lane" in result.detail
    assert bus.sent == []
    assert store.published == {}


def test_known_bad_a_failed_build_or_one_without_a_sha_flushes_nothing() -> None:
    store, bus = FakeStore(_rows(2)), FakeBus()
    handler = _on_build(store, bus)
    failed = asyncio.run(handler.handle(_event(status="failed")))
    no_sha = asyncio.run(handler.handle(_event(sha="")))
    assert failed.outcome is EnumTenantOutboxFlushOutcome.NOTHING_TO_FLUSH
    assert no_sha.outcome is EnumTenantOutboxFlushOutcome.NOTHING_TO_FLUSH
    assert bus.sent == []


def test_the_same_build_answers_with_the_same_command_id() -> None:
    handler = _on_build(FakeStore([]), FakeBus())
    first = asyncio.run(handler.handle(_event()))
    second = asyncio.run(handler.handle(_event()))
    assert first.command_id == second.command_id


def test_a_bare_flush_handler_builds_its_ports_from_the_overlay() -> None:
    store, bus = FakeStore(_rows(1)), FakeBus()
    built: list[int] = []

    def factory() -> tuple[FakeStore, FakeBus]:
        built.append(1)
        return store, bus

    bare = HandlerTenantOutboxFlush(topic="test.tenant.events", ports_factory=factory)
    handler = HandlerTenantOutboxFlushOnBuild(bare)
    asyncio.run(handler.handle(_event()))
    asyncio.run(handler.handle(_event(sha="d" * 40)))
    assert built == [1]
    assert len(store.published) == 1


def test_a_bare_flush_handler_whose_overlay_is_absent_answers_unavailable() -> None:
    def factory() -> tuple[FakeStore, FakeBus]:
        raise OSError("no overlay")

    bare = HandlerTenantOutboxFlush(topic="t", ports_factory=factory)
    result = asyncio.run(HandlerTenantOutboxFlushOnBuild(bare).handle(_event()))
    assert result.outcome is EnumTenantOutboxFlushOutcome.FAILED_STORE_UNAVAILABLE
