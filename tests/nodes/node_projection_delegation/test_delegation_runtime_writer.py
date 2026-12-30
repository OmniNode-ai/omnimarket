# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation projection is written inside the one runtime, not by its own process.

A runner-shaped handler (its own consume loop, its own pool) that does not
declare ``onex_runtime_inprocess_dispatch`` is treated by a folded runtime as a
standalone process: the runtime subscribes the topics and dispatches nothing, so
``delegation_events`` stops filling. This module proves the delegation node's
routed handler is the in-process writer, that its contract routes every
subscribed topic to it, and that one delivery through the runtime entry point
writes a ``delegation_events`` row in a real, migrated PostgreSQL schema.

The database is the ``INTEGRATION_POSTGRES_*`` one when its password is set (CI),
and otherwise a disposable native cluster the fixture starts. A host with
neither FAILS rather than skips: a skipped real-database proof exits 0 although
it proved nothing.
"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import quote
from uuid import UUID, uuid4

import asyncpg
import pytest
import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.delegation.wire.model_delegation_wire_request import (
    ModelDelegationRequest,
)
from omnibase_infra.runtime.auto_wiring import handler_wiring
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.topology import load_topology_profile

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.enums.enum_projection_noop_reason import EnumProjectionNoopReason
from omnimarket.models.delegation.wire.model_quality_gate import (
    NO_NAMED_TESTS_UNTESTED_REASON,
)
from omnimarket.models.model_projection_delivery_context_error import (
    ProjectionDeliveryContextMissingError,
)
from omnimarket.models.model_projection_request_noop import (
    EnumRequestNoopStage,
    ModelRequestNoopFields,
)
from omnimarket.nodes.node_projection_delegation.handlers import (
    handler_runtime_writer as writer_module,
)
from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    CLOUD_RUN_PROMPTS,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
    HandlerCloudRunPrompt,
)
from omnimarket.nodes.node_projection_request_noop_compute.handlers import (
    HandlerProjectionRequestNoopCompute,
)
from omnimarket.projection import runner as runner_module
from omnimarket.projection.runner import BaseProjectionRunner, MessageMeta
from omnimarket.protocols.protocol_projection_request_noop import (
    ProtocolProjectionRequestNoop,
)
from tests.test_omn15359_ac3_replay_real_postgres import (
    local_postgres as _native_cluster,
)
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _base_dsn,
    _provisioned_runner,
    _real_delegation_completed_payload,
)
from tests.test_omn19514_ticket_id_projection_real_postgres import _ROLES_SQL

_CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_projection_delegation/contract.yaml"
)

# pytest finds a fixture by module attribute; the dsn fixture below requests it
# by this name only when no INTEGRATION_POSTGRES_* database is configured.
local_postgres = _native_cluster


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.unit
def _reached() -> EnumRequestNoopStage:
    return EnumRequestNoopStage.CALL


class TestRequestNoopBoundary:
    def test_connection_loss_during_tenant_lookup_captures_once_per_delivery(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        tenant, run = uuid4(), uuid4()
        command = ModelDelegationRequest(
            prompt="Summarise the report.",
            task_type="document",
            correlation_id=run,
            tenant_id=str(tenant),
            emitted_at=datetime.now(UTC),
        ).model_dump(mode="json", exclude_none=True)
        delivery = command | {
            "_topic": "onex.cmd.omnibase-infra.delegation-request.v1",
            "_partition": 0,
            "_offset": 1,
        }
        lookup = AsyncMock(side_effect=[asyncpg.ConnectionDoesNotExistError(), tenant])
        monkeypatch.setattr(
            BaseProjectionRunner, "_connect_standalone_databases", AsyncMock()
        )
        monkeypatch.setattr(AsyncpgAdapter, "fetchval", lookup)
        container = ModelONEXContainer(enable_service_registry=True)
        asyncio.run(
            container.service_registry.register_instance(
                ProtocolProjectionRequestNoop, HandlerProjectionRequestNoopCompute()
            )
        )
        writer = DelegationProjectionWriter(container)
        expected = {"projected": False, "projection_noop_reason": "skipped"}
        try:
            with patch.object(
                writer_module,
                "capture_request_prompt",
                wraps=writer_module.capture_request_prompt,
            ) as capture:
                # The first lookup loses its connection. The writer holds the
                # prompt under the supplied tenant and finishes this delivery.
                assert writer.handle(delivery) == expected
                lookup.assert_awaited_once()
                capture.assert_called_once()
                assert CLOUD_RUN_PROMPTS.get(str(tenant), str(run)) == command["prompt"]
                # Redelivering the same offset starts another handle call.
                assert writer.handle(delivery) == expected
                assert lookup.await_count == capture.call_count == 2
        finally:
            writer.close()
            CLOUD_RUN_PROMPTS.discard(str(tenant), str(run))

    def test_returns_the_answer_unchanged_and_asks_once(self) -> None:
        answer = ModelRequestNoopFields(reason=EnumProjectionNoopReason.SKIPPED)
        ask = Mock(return_value=answer)

        fields, error_name = writer_module.ask_request_noop(ask, _reached)

        ask.assert_called_once_with()
        assert fields is answer
        assert error_name is None

    @pytest.mark.parametrize("error", [LookupError, ValueError, RuntimeError])
    def test_failure_returns_only_the_type_and_no_reason(
        self, error: type[Exception]
    ) -> None:
        ask = Mock(side_effect=error("private request text"))

        fields, error_name = writer_module.ask_request_noop(ask, _reached)

        ask.assert_called_once_with()
        assert error_name == error.__name__
        assert fields.reason is None

    @pytest.mark.parametrize(
        "signal", [KeyboardInterrupt, SystemExit, asyncio.CancelledError]
    )
    def test_control_flow_escapes(self, signal: type[BaseException]) -> None:
        ask = Mock(side_effect=signal())

        with pytest.raises(signal):
            writer_module.ask_request_noop(ask, _reached)
        ask.assert_called_once_with()


class _OneMessageConsumer:
    """Hands ``run`` one record in its first session, then asks the runner to stop."""

    def __init__(self, runner: HandlerCloudRunPrompt, records: list[Any]) -> None:
        self._runner = runner
        self._records = records

    async def start(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def __aiter__(self) -> _OneMessageConsumer:
        return self

    async def __anext__(self) -> Any:
        if self._records:
            return self._records.pop(0)
        await self._runner.shutdown()
        raise StopAsyncIteration


class TestOneDeliveryCallsProjectEventOnce:
    @pytest.mark.parametrize("first_call_raises", [False, True])
    def test_through_the_runtime_entry(
        self, monkeypatch: pytest.MonkeyPatch, first_call_raises: bool
    ) -> None:
        project = AsyncMock(
            side_effect=[OSError("lost"), False]
            if first_call_raises
            else [False, False]
        )
        monkeypatch.setattr(
            BaseProjectionRunner, "_connect_standalone_databases", AsyncMock()
        )
        monkeypatch.setattr(HandlerCloudRunPrompt, "project_event", project)
        writer = DelegationProjectionWriter(ModelONEXContainer())
        delivery = {
            "_topic": "onex.cmd.omnibase-infra.delegation-request.v1",
            "_partition": 0,
            "_offset": 1,
        }
        try:
            if first_call_raises:
                with pytest.raises(OSError, match="lost"):
                    writer.handle(delivery)
            else:
                assert writer.handle(delivery) == {"projected": False}
            assert project.await_count == 1
        finally:
            writer.close()

    @pytest.mark.parametrize("first_call_raises", [False, True])
    async def test_through_the_base_run_loop(
        self, monkeypatch: pytest.MonkeyPatch, first_call_raises: bool
    ) -> None:
        project = AsyncMock(
            side_effect=[OSError("lost"), False]
            if first_call_raises
            else [False, False]
        )
        commit = AsyncMock()
        runner = HandlerCloudRunPrompt(publish_fn=AsyncMock())
        record = Mock(
            topic="onex.cmd.omnibase-infra.delegation-request.v1",
            partition=0,
            offset=1,
            value=b'{"correlation_id": "one-delivery"}',
        )
        records = [record]
        for name in ("_connect_standalone_databases", "_close_standalone_databases"):
            monkeypatch.setattr(BaseProjectionRunner, name, AsyncMock())
        monkeypatch.setattr(
            BaseProjectionRunner, "_start_health_server_if_configured", Mock()
        )
        monkeypatch.setattr(
            BaseProjectionRunner, "kafka_bootstrap_servers", "unused:9092"
        )
        monkeypatch.setattr(HandlerCloudRunPrompt, "project_event", project)
        monkeypatch.setattr(HandlerCloudRunPrompt, "_commit_message", commit)
        monkeypatch.setattr(runner_module, "RETRY_BASE_DELAY", 0)
        monkeypatch.setattr(
            runner_module,
            "AIOKafkaConsumer",
            lambda *_a, **_k: _OneMessageConsumer(runner, records),
        )

        await asyncio.wait_for(runner.run(), timeout=30)

        assert project.await_count == 1
        assert commit.await_count == (0 if first_call_raises else 1)


class TestTheContractRoutesTheInProcessWriter:
    async def test_auto_wiring_injects_the_runtime_container(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("ONEX_ACTIVE_RUNTIME_PACKAGES", raising=False)
        manifest = discover_contracts_from_paths([_CONTRACT])
        assert not manifest.errors
        topology = load_topology_profile("local")
        # Boot validates the bindings. No subscriber starts or opens a database.
        for database in topology.databases.values():
            for binding in database.bindings.values():
                if binding.dsn_env:
                    monkeypatch.setenv(binding.dsn_env, "postgresql:///unused")

        container = ModelONEXContainer(enable_service_registry=True)
        # Observe the real instances passed to the runtime's projection callbacks.
        with patch.object(
            handler_wiring,
            "_make_projection_dispatch_callback",
            wraps=handler_wiring._make_projection_dispatch_callback,
        ) as callbacks:
            report = await handler_wiring.wire_from_manifest(
                manifest,
                MessageDispatchEngine(),
                container=container,
                topology=topology,
                environment="local",
                subscribe_immediately=False,
            )
        assert report.total_wired == 1, report.results
        assert not report.quarantined_handlers
        assert callbacks.call_count == len(_contract()["handler_routing"]["handlers"])
        for call in callbacks.call_args_list:
            writer = call.args[0]
            assert isinstance(writer, DelegationProjectionWriter)
            assert writer._container is container

    def test_the_writer_declares_in_process_dispatch(self) -> None:
        assert DelegationProjectionWriter.onex_runtime_inprocess_dispatch is True
        # OMN-27474 AC5: the writer composes the cloud-run prompt runner, the
        # delegation runner plus the hold of each request's prompt.
        assert DelegationProjectionWriter.runner_type is HandlerCloudRunPrompt
        assert issubclass(HandlerCloudRunPrompt, DelegationProjectionRunner)

    def test_the_runner_alone_is_not_dispatched_in_process(self) -> None:
        # The runner owns a consume loop: it stays the standalone entry, and the
        # writer composes it per delivery.
        assert not getattr(
            DelegationProjectionRunner, "onex_runtime_inprocess_dispatch", False
        )
        assert not getattr(
            HandlerCloudRunPrompt, "onex_runtime_inprocess_dispatch", False
        )

    def test_every_subscribed_topic_is_routed_to_the_writer_alone(self) -> None:
        contract = _contract()
        subscribed = set(contract["event_bus"]["subscribe_topics"])
        routes = contract["handler_routing"]["handlers"]
        assert {route["handler"]["name"] for route in routes} == {
            "DelegationProjectionWriter"
        }
        assert {route["topic"] for route in routes} == subscribed
        # The top-level handler stays the pure fold the writer's helpers come
        # from; it is not routed, so it is never dispatched beside the writer.
        assert contract["handler"]["class"] == "HandlerProjectionDelegation"
        assert subscribed == set(DelegationProjectionRunner().subscribe_topics)


@pytest.fixture
async def dsn(request: pytest.FixtureRequest) -> str | None:
    """None selects the INTEGRATION_POSTGRES_* database; else a local cluster."""
    if os.environ.get(
        "INTEGRATION_POSTGRES_PASSWORD", os.environ.get("POSTGRES_PASSWORD", "")
    ):
        return None
    try:
        pg = request.getfixturevalue("local_postgres")[0]
    except pytest.skip.Exception as exc:
        pytest.fail(f"a skip is not a pass: no real Postgres to prove on ({exc})")
    url = f"postgresql://{pg.user}@/{pg.database}?host={pg.host}&port={pg.port}"
    admin = await asyncpg.connect(url)
    try:
        await admin.execute(_ROLES_SQL)
        await admin.execute("CREATE SCHEMA IF NOT EXISTS omninode_internal")
    finally:
        await admin.close()
    return url


@pytest.mark.integration
class TestOneRuntimeDeliveryWritesTheRow:
    @pytest.mark.parametrize("sparse_first", [False, True])
    async def test_untested_reason_survives_sparse_terminal(
        self, dsn: str | None, sparse_first: bool
    ) -> None:
        correlation_id = str(uuid4())
        completed = _real_delegation_completed_payload(
            correlation_id=correlation_id, tenant_id="beta-business-proof"
        )
        sparse = dict(completed, failure_reason="completed")
        del sparse["task_type"]
        completed["task_type"] = "code_generation"
        completed["rule_evaluations"] = [
            {
                "rule": "passes_existing_tests",
                "enforcement": "scored",
                "passed": False,
                "detail": NO_NAMED_TESTS_UNTESTED_REASON,
            }
        ]
        events = (sparse, completed) if sparse_first else (completed, sparse)
        async with _provisioned_runner(dsn) as (runner, admin_conn, _schema):
            for offset, event in enumerate(events):
                assert await runner.project_event(
                    runner._topic_delegation_completed,
                    event,
                    MessageMeta(partition=0, offset=offset, fallback_id=correlation_id),
                )
            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None
            assert row["task_type"] == "code_generation"
            assert row["quality_gate_detail"] == NO_NAMED_TESTS_UNTESTED_REASON
            assert row["terminal_ok"] is True
            assert row["content_verdict"] == "undetermined"
            assert row["quality_gate_passed"] is None
            assert row["actual_score"] is None

    async def test_a_delivery_through_the_writer_stores_a_delegation_row(
        self, dsn: str | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        try:
            provisioned = _provisioned_runner(dsn)
            runner, admin_conn, schema = await provisioned.__aenter__()
        except pytest.skip.Exception as exc:
            pytest.fail(f"a skip is not a pass: no real Postgres to prove on ({exc})")
        adapters: list[AsyncpgAdapter] = []
        base = dsn or _base_dsn()
        joiner = "&" if "?" in base else "?"
        scoped_dsn = f"{base}{joiner}search_path={quote(schema)},public"

        async def connect_fixture_database(self: BaseProjectionRunner) -> None:
            # The hermetic suite proves per-binding resolution and wrong-principal
            # refusal. This fixture supplies the isolated, migrated real schema.
            self._db = AsyncpgAdapter(dsn=scoped_dsn)
            adapters.append(self._db)
            await self._db.connect()

        monkeypatch.setattr(
            BaseProjectionRunner,
            "_connect_standalone_databases",
            connect_fixture_database,
        )
        writer = DelegationProjectionWriter(ModelONEXContainer())
        try:
            correlation_id = str(uuid4())
            request: dict[str, Any] = {
                "_topic": runner._topic_delegation_completed,
                "_partition": 3,
                "_offset": 7,
                **_real_delegation_completed_payload(
                    correlation_id=correlation_id, tenant_id="beta-business-proof"
                ),
            }

            # The runtime calls handle() synchronously; it owns its event loop.
            result = await asyncio.to_thread(writer.handle, request)

            assert result == {"projected": True}
            row = await admin_conn.fetchrow(
                "SELECT * FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert row is not None, "the in-process delivery must land a row"
            assert row["tenant_id"] == UUID("91c74442-1233-4c97-b191-911a10346fdf")
            assert row["task_type"] == "code-review"
            assert row["quality_gate_passed"] is True
            assert len(adapters) == 1, "the delivery opened its own pool"
            assert all(adapter._pool is not None for adapter in adapters), (
                "OMN-23196: the pool outlives the delivery that opened it"
            )

            # A redelivery of the same event keeps one row (UPSERT on correlation_id)
            # and reuses the pool the first delivery opened.
            again = await asyncio.to_thread(writer.handle, request)
            assert again == {"projected": True}
            assert len(adapters) == 1, "the redelivery opened another pool"
            count = await admin_conn.fetchval(
                "SELECT count(*) FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert count == 1
            await asyncio.to_thread(writer.close)
            assert all(adapter._pool is None for adapter in adapters), (
                "closing the writer closes its pool"
            )
        finally:
            await asyncio.to_thread(writer.close)
            await provisioned.__aexit__(None, None, None)

    async def test_a_boundary_failure_terminal_opens_no_pool_and_stores_no_row(
        self,
        dsn: str | None,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """OMN-27557: answered before any pool opens, and its duration is still logged."""
        caplog.set_level(logging.INFO, logger="omnimarket.handlers.delivery_timing")
        try:
            provisioned = _provisioned_runner(dsn)
            runner, admin_conn, _schema = await provisioned.__aenter__()
        except pytest.skip.Exception as exc:
            pytest.fail(f"a skip is not a pass: no real Postgres to prove on ({exc})")
        opened: list[BaseProjectionRunner] = []

        async def count_pool_opens(self: BaseProjectionRunner) -> None:
            opened.append(self)

        monkeypatch.setattr(
            BaseProjectionRunner, "_connect_standalone_databases", count_pool_opens
        )
        writer = DelegationProjectionWriter(ModelONEXContainer())
        try:
            correlation_id = str(uuid4())
            request: dict[str, Any] = {
                "_topic": runner._topic_delegate_skill_failed,
                "_partition": 3,
                "_offset": 9,
                "correlation_id": correlation_id,
                "status": "failed",
                "failure_code": "ONEX_CORE_095",
                "failure_reason": "handler refused the command",
            }
            result = await asyncio.to_thread(writer.handle, request)
            assert result == {"projected": True}
            assert opened == [], "a boundary failure terminal opened a pool"
            timed = [m for m in caplog.messages if "handler_duration_ms=" in m]
            assert len(timed) == 1, "the acknowledged delivery logged no duration"
            count = await admin_conn.fetchval(
                "SELECT count(*) FROM delegation_events WHERE correlation_id = $1",
                correlation_id,
            )
            assert count == 0
        finally:
            await asyncio.to_thread(writer.close)
            await provisioned.__aexit__(None, None, None)

    async def test_a_held_request_writes_no_row_and_one_without_coordinates_is_refused(
        self, dsn: str | None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OMN-28681: refused before any pool opens; a held request stores nothing."""
        try:
            provisioned = _provisioned_runner(dsn)
            _runner, admin_conn, schema = await provisioned.__aenter__()
        except pytest.skip.Exception as exc:
            pytest.fail(f"a skip is not a pass: no real Postgres to prove on ({exc})")
        adapters: list[AsyncpgAdapter] = []
        base = dsn or _base_dsn()
        joiner = "&" if "?" in base else "?"
        scoped_dsn = f"{base}{joiner}search_path={quote(schema)},public"

        async def connect_fixture_database(self: BaseProjectionRunner) -> None:
            self._db = AsyncpgAdapter(dsn=scoped_dsn)
            adapters.append(self._db)
            await self._db.connect()

        monkeypatch.setattr(
            BaseProjectionRunner,
            "_connect_standalone_databases",
            connect_fixture_database,
        )
        writer = DelegationProjectionWriter(ModelONEXContainer())
        try:
            command = ModelDelegationRequest(
                prompt="Summarise the report in three bullets.",
                task_type="document",
                correlation_id=uuid4(),
                tenant_id="beta-business-proof",
                emitted_at=datetime.now(UTC),
            ).model_dump(mode="json", exclude_none=True)
            unplaced = command | {
                "_topic": next(
                    topic
                    for topic in _contract()["event_bus"]["subscribe_topics"]
                    if "delegation-request" in topic
                ),
                "_partition": 3,
            }

            with pytest.raises(ProjectionDeliveryContextMissingError):
                await asyncio.to_thread(writer.handle, unplaced)
            assert adapters == [], "a delivery without an offset opened a pool"

            result = await asyncio.to_thread(writer.handle, unplaced | {"_offset": 11})
            assert result == {"projected": False}
            count = await admin_conn.fetchval(
                "SELECT count(*) FROM delegation_events WHERE correlation_id = $1",
                command["correlation_id"],
            )
            assert count == 0
        finally:
            await asyncio.to_thread(writer.close)
            await provisioned.__aexit__(None, None, None)
