# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the one-open-claim decision is asked (OMN-28694): inside the store's lock, after the request-id look.

Both bindings that append: the serve's handler on a bus store, and the runtime-hosted append node with that
handler as its injected appender. The decision is a stand-in that reports what it could see when it was asked.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest

from omnimarket.enums.enum_lane_open_claim import EnumLaneAdmission
from omnimarket.models.model_lane_open_claim import (
    ModelLaneAdmissionResult,
    ModelLaneOpenClaimComputeRequest,
    ModelLaneOpenClaimComputeResult,
)
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_lane_open_claim_compute.handlers import (
    HandlerLaneOpenClaimCompletionCompute,
    HandlerLaneOpenClaimHistoryCompute,
    HandlerLaneOpenClaimPlanCompute,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    LEDGER_NAME,
    PostgresLedgerStore,
    ReducerBusJudge,
    projection_latest_row_types,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    LANE_OPEN_CLAIM_PROTOCOL,
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    NoLedgerFile,
    load_append_if_absent_policy,
)
from omnimarket.nodes.node_work_ledger_runtime_append_effect.handlers.handler_work_ledger_runtime_append import (
    HandlerWorkLedgerRuntimeAppend,
)
from omnimarket.nodes.node_work_ledger_runtime_append_effect.protocols.protocol_runtime_ledger_appender import (
    ProtocolRuntimeLedgerAppender,
    ProtocolRuntimeWriterPrincipal,
)
from omnimarket.protocols.protocol_lane_open_claim import (
    ProtocolLaneOpenClaimCompletion,
    ProtocolLaneOpenClaimHistory,
    ProtocolLaneOpenClaimPlan,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    new_lane,
)
from tests.nodes.node_lane_open_claim_compute.test_one_open_claim_per_lane_append import (
    _database,
    _in_database,
    database,
)

__all__ = ["database"]

pytestmark = [pytest.mark.integration, pytest.mark.timeout(120)]

_WRITER = "developer"


class _Services:
    def __init__(self, services: dict[type, object]) -> None:
        self._services = services

    def get_service(self, key: type) -> object:
        return self._services[key]


class _Seen:
    """The order of the store's calls, and what stood when the decision was asked."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.locks_at_decision: list[int] = []


class _MemoryStore(InMemoryBusLedgerStore):
    def __init__(self, seen: _Seen) -> None:
        super().__init__()
        self.seen = seen
        self.holders = 0

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        with super().exclusive():
            self.holders += 1
            try:
                yield
            finally:
                self.holders -= 1

    def lookup(self, request_id: UUID) -> Any:
        self.seen.calls.append("lookup")
        return super().lookup(request_id)

    def locks_held(self) -> int:
        return self.holders


class _DatabaseStore(PostgresLedgerStore):
    def __init__(self, seen: _Seen, dsn: str) -> None:
        super().__init__(
            dsn, latest_row_types=projection_latest_row_types(), window_hours=48
        )
        self.seen = seen
        self.probe_dsn = dsn

    def lookup(self, request_id: UUID) -> Any:
        self.seen.calls.append("lookup")
        return super().lookup(request_id)

    def locks_held(self) -> int:
        """The advisory locks another session sees granted in this database."""

        async def count() -> int:
            connection = await asyncpg.connect(self.probe_dsn)
            try:
                return int(
                    await connection.fetchval(
                        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
                    )
                )
            finally:
                await connection.close()

        return asyncio.run(count())


class _Decision:
    def __init__(self, seen: _Seen, store: Any) -> None:
        self.seen, self.store = seen, store

    def handle(
        self, request: ModelLaneOpenClaimComputeRequest
    ) -> ModelLaneOpenClaimComputeResult:
        self.seen.calls.append("decision")
        self.seen.locks_at_decision.append(self.store.locks_held())
        return ModelLaneOpenClaimComputeResult(
            admit=ModelLaneAdmissionResult(
                verdict=EnumLaneAdmission.ACCEPT,
                outstanding_runs=(),
                outstanding_positions=(),
            )
        )


def _append_handler(store: Any, judge: Any, seen: _Seen) -> Any:
    handler = HandlerWorkLedgerAppendEffect(
        None,
        NoLedgerFile(),
        "h1",
        writer_principals=(_WRITER,),
        append_if_absent=load_append_if_absent_policy(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        bus_store=store,
        bus_judge=judge,
    )
    handler.bind_lane_open_claim(
        _Services(
            {
                LANE_OPEN_CLAIM_PROTOCOL: _Decision(seen, store),
                ProtocolLaneOpenClaimPlan: HandlerLaneOpenClaimPlanCompute(),
                ProtocolLaneOpenClaimHistory: HandlerLaneOpenClaimHistoryCompute(),
                ProtocolLaneOpenClaimCompletion: HandlerLaneOpenClaimCompletionCompute(),
            }
        ),
        lambda: "refuse",
    )
    return handler


@pytest.fixture(params=["memory", "postgres"])
def binding_store(request: pytest.FixtureRequest) -> Iterator[tuple[Any, Any, _Seen]]:
    seen = _Seen()
    if request.param == "memory":
        yield _MemoryStore(seen), InMemoryBusLedgerJudge(), seen
        return
    admin = request.getfixturevalue("database")
    name = f"olc_{uuid4().hex[:12]}"
    asyncio.run(_database(admin, name))
    store = _DatabaseStore(seen, _in_database(admin, name))
    try:
        yield store, ReducerBusJudge(store, ledger_name=LEDGER_NAME), seen
    finally:
        asyncio.run(_database(admin, name, drop=True))


@pytest.mark.parametrize("binding", ["bus", "runtime"])
def test_one_open_claim_per_lane_road_asks_inside_the_lock_after_the_request_look(
    binding_store: tuple[Any, Any, _Seen], binding: str
) -> None:
    store, judge, seen = binding_store
    appender = _append_handler(store, judge, seen)
    request_id = uuid4()
    row = claim_row(new_lane(), "rlane-a-1", "2026-12-01T10:00:00Z")
    request = ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=row.replace("{req}", str(request_id)),
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )
    if binding == "bus":

        def send() -> Any:
            return appender.handle(request, writer_principal=_WRITER)

    else:
        runtime = HandlerWorkLedgerRuntimeAppend(
            _Services(
                {
                    ProtocolRuntimeLedgerAppender: appender,
                    ProtocolRuntimeWriterPrincipal: SimpleNamespace(principal=_WRITER),
                }
            )
        )

        def send() -> Any:
            return runtime.handle(request)

    assert send().status == "accepted"
    assert seen.calls == ["lookup", "decision"], seen.calls
    assert len(seen.locks_at_decision) == 1
    assert seen.locks_at_decision[0] >= 1
    # The same request again is answered by its id; the decision is not asked a second time.
    assert send().status == "duplicate"
    assert seen.calls == ["lookup", "decision", "lookup"], seen.calls
    assert store.locks_held() == 0
