# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Quarantine replay of delegation terminals through the delegation writer.

The quarantine record carries ``original_topic``, ``original_payload`` (the
whole dead letter), ``original_correlation_id`` and the dead-letter
coordinates; it carries no source topic partition and offset. The writer is the
real one; only its database is a double.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Mapping
from typing import Any
from unittest.mock import AsyncMock
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from omnibase_core.models.delegation.wire import EnumTierCostType, ModelTierCost
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
)

from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._delegation_boundary import (
    DelegationRedriveBoundary,
    _RedriveWriter,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_delegation import (
    DelegationQuarantineProjection,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers.handler_projection_dlq_redrive import (
    HandlerProjectionDlqRedrive,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    EnumRedriveVerdict,
    ModelProjectionDlqRedriveRequest,
    ModelQuarantineProjectionCounts,
    ModelQuarantineReplayReport,
)

pytestmark = pytest.mark.unit

FAILED_TOPIC = "onex.evt.omnibase-infra.delegation-failed.v1"
COMPLETED_TOPIC = "onex.evt.omnibase-infra.delegation-completed.v1"
EVENTS = "delegation_events"
APPLIED = "delegation_budget_applied_events"
TENANT = "7d1f3c2a-9b4e-4f6a-8c1d-2e3f4a5b6c7d"
TENANT_SLUG = "registered-by-slug"
CID = "5120dd9c-4205-4407-8342-f859469d3641"


def _terminal(
    cid: str = CID, *, passed: bool = False, tenant: str | None = TENANT
) -> dict[str, Any]:
    return {
        "correlation_id": cid,
        "tenant_id": tenant,
        "task_type": "reasoning",
        "model_used": "model-1",
        "quality_passed": passed,
        "failure_reason": "" if passed else "quality_gate_rejected",
        "latency_ms": 12_000,
        "prompt_tokens": 88,
        "completion_tokens": 9532,
        "total_tokens": 9620,
        "cumulative_attempt_cost": 0.01924,
        "final_attempt_cost": 0.01924,
        "cost_tier_name": "cheap_cloud",
    }


def _quarantined(topic: str, event: dict[str, Any]) -> bytes:
    cid = str(event.get("correlation_id") or "")
    return json.dumps(
        {
            "quarantine_class": "parsed_dlq_record",
            "quarantined_by": "node_dlq_replay_effect",
            "reason": "max replay count reached",
            "original_topic": topic,
            "original_correlation_id": cid,
            "source_dlq_topic": "onex.dlq.omnibase-infra.events.v1",
            "source_dlq_partition": 0,
            "source_dlq_offset": 7,
            "original_payload": {
                "original_topic": topic,
                "original_message": {"value": json.dumps({"payload": event})},
                "failure_reason": "ConnectionRefusedError: connection refused",
                "correlation_id": cid,
                "retry_count": 5,
            },
        }
    ).encode()


_CAPPED = ModelTierCost(
    cost_type=EnumTierCostType.BUDGETED,
    rate_per_1k_usd=0.01,
    monthly_cap_usd=1.0,
    overage_rate_per_1k_usd=0.05,
)
_UNCAPPED = ModelTierCost(cost_type=EnumTierCostType.METERED, rate_per_1k_usd=0.01)
_NODES = "omnimarket.nodes."


def _price_tiers(monkeypatch: pytest.MonkeyPatch, cost: ModelTierCost) -> None:
    """Every named tier costs ``cost``; a row that names no tier has no price."""
    for module in (
        "node_projection_delegation.handlers.handler_delegation",
        "node_projection_dlq_redrive_effect.handlers._quarantine_delegation",
    ):
        monkeypatch.setattr(
            f"{_NODES}{module}.resolve_tier_cost",
            lambda tier: cost if tier else None,
        )


@pytest.fixture(autouse=True)
def _capped_tier(monkeypatch: pytest.MonkeyPatch) -> None:
    """A capped tier, so a terminal owes a budget drawdown beside its row."""
    _price_tiers(monkeypatch, _CAPPED)


class Quarantine:
    def __init__(self, values: list[bytes]) -> None:
        self.values = values

    async def read_records(self, topic: str) -> AsyncIterator[tuple[int, int, bytes]]:
        for offset, value in enumerate(self.values):
            yield 0, offset, value


class Store:
    """The statements the delegation writer and the replay's reads issue."""

    def __init__(self, *, refuse_budget: int = 0) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        # correlation id -> the tenant its drawdown is filed under
        self.applied: dict[str, str] = {}
        self.writes = 0
        self.refuse_budget = refuse_budget

    async def connect(self) -> None:
        """Nothing to open in this double."""

    async def close(self) -> None:
        """Nothing to close in this double."""

    async def fetchval(self, sql: str, *args: Any) -> str | None:
        """The tenant registry mirror, holding one tenant."""
        return TENANT if args and str(args[0]) in (TENANT, TENANT_SLUG) else None

    async def execute(
        self, sql: str, *args: Any, tenant: str | None = None, **_: Any
    ) -> list[dict[str, Any]]:
        if "snapshot_grain" in sql:
            return []
        if sql.lstrip().startswith("WITH applied AS"):
            if self.refuse_budget:
                self.refuse_budget -= 1
                raise ConnectionRefusedError("connection refused")
            self.writes += 1
            self.applied[str(args[3])] = str(args[0])
            return []
        if sql.startswith(f"INSERT INTO {EVENTS} "):
            self.writes += 1
            columns = sql.split("(", 1)[1].split(")", 1)[0].split(", ")
            row = dict(zip(columns, args, strict=False))
            self.rows[str(row["correlation_id"])] = row
            return [row]
        if sql.startswith("SELECT"):
            wanted = args[0] if isinstance(args[0], list) else [args[0]]
            if APPLIED in sql:
                found: list[dict[str, Any]] = [
                    {"correlation_id": c}
                    for c in wanted
                    if self.applied.get(c) == tenant  # row-level security
                ]
            else:
                found = [self.rows[c] for c in wanted if c in self.rows]
            return found
        self.writes += 1
        return []


def _handler(values: list[bytes], store: Store) -> HandlerProjectionDlqRedrive:
    runner = DelegationProjectionRunner(publish_fn=AsyncMock())
    # An instance attribute, so the writer's own database is the double.
    vars(runner)["_db"] = store

    def load(spec: Mapping[str, Any]) -> Any:
        if spec["node"] != "node_projection_delegation":
            return object()
        return DelegationQuarantineProjection(
            spec, boundary=lambda: DelegationRedriveBoundary(runner)
        )

    return HandlerProjectionDlqRedrive(
        quarantine_reader=lambda: Quarantine(values), projection_loader=load
    )


async def _run(
    values: list[bytes], store: Store, **request: Any
) -> tuple[EnumRedriveVerdict, ModelQuarantineReplayReport]:
    result = await _handler(values, store).handle(
        ModelProjectionDlqRedriveRequest(from_quarantine=True, **request)
    )
    assert result.quarantine is not None
    return result.verdict, result.quarantine


def _counts(
    report: ModelQuarantineReplayReport, topic: str
) -> ModelQuarantineProjectionCounts:
    return next(c for c in report.projections if c.topic == topic)


async def test_without_write_nothing_is_written() -> None:
    store = Store()
    verdict, report = await _run([_quarantined(FAILED_TOPIC, _terminal())], store)
    assert verdict is EnumRedriveVerdict.DRY_RUN
    assert store.writes == 0
    assert report.no_writer_by_topic == {}
    assert _counts(report, FAILED_TOPIC).replayable == 1
    assert _counts(report, FAILED_TOPIC).present_before == {EVENTS: 0, APPLIED: 0}


@pytest.mark.parametrize(
    ("topic", "passed"), [(FAILED_TOPIC, False), (COMPLETED_TOPIC, True)]
)
async def test_write_writes_the_row_and_a_second_run_changes_nothing(
    topic: str, passed: bool
) -> None:
    store = Store()
    values = [_quarantined(topic, _terminal(passed=passed))]
    verdict, report = await _run(values, store, write=True)
    assert verdict is EnumRedriveVerdict.REDRIVEN, report.named
    assert _counts(report, topic).present_after == {EVENTS: 1, APPLIED: 1}
    assert store.rows[CID]["tenant_id"] == TENANT
    assert store.rows[CID]["quality_gate_passed"] is passed

    writes, rows = store.writes, dict(store.rows)
    verdict, again = await _run(values, store, write=True)
    assert verdict is EnumRedriveVerdict.REDRIVEN
    assert (store.writes, store.rows) == (writes, rows)
    assert _counts(again, topic).present_before == {EVENTS: 1, APPLIED: 1}


async def test_a_run_cut_between_the_row_and_its_budget_is_completed() -> None:
    store = Store(refuse_budget=1)
    values = [_quarantined(FAILED_TOPIC, _terminal())]
    verdict, report = await _run(values, store, write=True)
    assert verdict is EnumRedriveVerdict.PARTIAL
    assert _counts(report, FAILED_TOPIC).failed == 1
    assert (CID in store.rows, CID in store.applied) == (True, False)

    verdict, _ = await _run(values, store, write=True)
    assert verdict is EnumRedriveVerdict.REDRIVEN
    assert CID in store.applied


async def test_refused_records_are_counted_and_named() -> None:
    store = Store()
    no_cid = {k: v for k, v in _terminal().items() if k != "correlation_id"}
    bad = {**_terminal("0b0f3c56-2f9e-4d0c-9c55-3b1d5f1a0a01"), "latency_ms": "soon"}
    unknown = _terminal(
        "d4396b48-e783-4523-98b1-5f795b5f7b51", tenant="never-registered-tenant"
    )
    verdict, report = await _run(
        [_quarantined(FAILED_TOPIC, e) for e in (no_cid, bad, unknown)],
        store,
        write=True,
    )
    assert verdict is EnumRedriveVerdict.PARTIAL
    assert report.unreadable == 1
    assert _counts(report, FAILED_TOPIC).failed == 2
    assert _counts(report, FAILED_TOPIC).replayed == 0
    assert store.rows == {}
    assert sorted(n.offset for n in report.named) == [0, 1, 2]


def _stand_in_databases(monkeypatch: pytest.MonkeyPatch, store: Store) -> None:
    """The writer the handler builds for itself opens ``store``."""

    async def _open(writer: _RedriveWriter) -> None:
        vars(writer)["_db"] = store

    async def _close(writer: _RedriveWriter) -> None:
        return None

    monkeypatch.setattr(_RedriveWriter, "open_databases", _open)
    monkeypatch.setattr(_RedriveWriter, "close_databases", _close)


async def test_the_default_loader_writes_the_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No loader is injected, so the loader and the boundary the handler defaults to are what run."""
    store = Store()
    _stand_in_databases(monkeypatch, store)
    monkeypatch.setattr(_RedriveWriter, "get_publish_fn", AsyncMock(return_value=None))
    handler = HandlerProjectionDlqRedrive(
        quarantine_reader=lambda: Quarantine([_quarantined(FAILED_TOPIC, _terminal())])
    )
    result = await handler.handle(
        ModelProjectionDlqRedriveRequest(from_quarantine=True, write=True)
    )
    assert result.verdict is EnumRedriveVerdict.REDRIVEN
    assert store.rows[CID]["tenant_id"] == TENANT


async def test_a_replay_of_many_records_stops_every_producer_it_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The writer builds its own producer here; only the broker client is a double."""
    producers: list[Any] = []

    def build(**_: Any) -> Any:
        producer = AsyncMock()
        producers.append(producer)
        return producer

    store = Store()
    _stand_in_databases(monkeypatch, store)
    monkeypatch.setattr(
        _RedriveWriter,
        "kafka_bootstrap_servers",
        property(lambda _writer: "broker.invalid:9092"),
    )
    monkeypatch.setattr("omnimarket.projection.runner.AIOKafkaProducer", build)
    values = [
        _quarantined(FAILED_TOPIC, _terminal(str(uuid5(NAMESPACE_URL, f"run-{n}"))))
        for n in range(25)
    ]
    result = await HandlerProjectionDlqRedrive(
        quarantine_reader=lambda: Quarantine(values)
    ).handle(ModelProjectionDlqRedriveRequest(from_quarantine=True, write=True))

    assert result.verdict is EnumRedriveVerdict.REDRIVEN
    assert result.reprojected == 25
    started = sum(p.start.await_count for p in producers)
    stopped = sum(p.stop.await_count for p in producers)
    assert started > 0
    assert stopped == started
    assert all(p.stop.await_count == p.start.await_count for p in producers)


async def test_a_row_that_holds_no_terminal_yet_is_given_one() -> None:
    store = Store()
    store.rows[CID] = {"correlation_id": CID, "tenant_id": TENANT, "terminal_ok": None}
    verdict, report = await _run(
        [_quarantined(FAILED_TOPIC, _terminal())], store, write=True
    )
    assert verdict is EnumRedriveVerdict.REDRIVEN, report.named
    assert store.rows[CID]["terminal_ok"] is False


async def test_a_second_run_changes_nothing_for_a_tier_with_no_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _price_tiers(monkeypatch, _UNCAPPED)
    store = Store()
    values = [_quarantined(FAILED_TOPIC, _terminal())]
    await _run(values, store, write=True)
    assert (CID in store.rows, CID in store.applied) == (True, False)

    writes, rows = store.writes, dict(store.rows)
    verdict, _ = await _run(values, store, write=True)
    assert verdict is EnumRedriveVerdict.REDRIVEN
    assert (store.writes, store.rows) == (writes, rows)


async def test_a_second_run_changes_nothing_for_a_tenant_declared_by_slug() -> None:
    store = Store()
    values = [_quarantined(FAILED_TOPIC, _terminal(tenant=TENANT_SLUG))]
    await _run(values, store, write=True)
    assert store.rows[CID]["tenant_id"] == TENANT
    assert store.applied[CID] == TENANT_SLUG

    writes, rows = store.writes, dict(store.rows)
    verdict, _ = await _run(values, store, write=True)
    assert verdict is EnumRedriveVerdict.REDRIVEN
    assert (store.writes, store.rows) == (writes, rows)


async def test_the_runtimes_failure_notice_is_declined_not_failed() -> None:
    notice = ModelBoundaryFailureTerminal(
        correlation_id=UUID(CID),
        failure_class="ProtocolConfigurationError",
        retryable=False,
        failure_reason="the command could not be handled",
        origin_topic="onex.cmd.omnibase-infra.delegation-request.v1",
    ).model_dump(mode="json")
    store = Store()
    verdict, report = await _run(
        [_quarantined(FAILED_TOPIC, notice)], store, write=True
    )
    assert verdict is EnumRedriveVerdict.REDRIVEN, report.named
    counts = _counts(report, FAILED_TOPIC)
    assert (counts.declined, counts.failed, counts.replayed) == (1, 0, 0)
    assert store.writes == 0
