# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Event Chain Gate — the projection WRITE seam (OMN-16831, OMN-16976).

Why this suite exists, separately from ``test_event_chain_gate.py``.

That file gates chains whose terminal is an EVENT: a message goes in, a typed
model comes out on a declared topic, and the whole thing is provable with no
database. This file gates the other half — chains whose terminal is a durable
ROW. ``node_projection_delegation`` is one: its contract's own ``golden_path``
says "projection handler upserts row into delegation_events table", and its
terminal event ``onex.evt.omnimarket.projection-delegation-applied.v1`` is
gated by the runtime on ``rows_upserted >= 1`` (OMN-13360). No row, no terminal.

The outage this gate is written from.

``omnidash_analytics.delegation_events`` held **zero** rows on the .201 dev lane
while delegations completed successfully end to end — two of them on
2026-08-28 with real inference and real token counts. The node was subscribed,
the topic addressing was right, the payload validated, and
``HandlerProjectionDelegation.handle()` was entered. It then died on its first
touch of the database:

    ProjectionTenantContextError: [ONEX_CORE_081_OPERATION_FAILED]
    Tenant projection has no cryptographically verified authority

``delegation_events`` is classified TENANT domain by this repo's contract
(``db_io.db_tables[].schema: tenant``, OMN-15423). Every TENANT-domain read and
write in the runtime goes through ``TenantProjectionTableOperation``, which
demands a ``VerifiedProjectionTenantAuthority``. That capability has a sealed
constructor and is mintable only by verifying a signed ``ModelMessageEnvelope``
— and ``bind_projection_tenant_authority`` has zero non-test call sites in the
shipped ``omnibase_infra`` package. This repo already asserts that absence on
purpose, in ``tests/unit/projection/test_house_tenant_default_ratchet.py``.

So the write path is not slow, not flaky and not misconfigured. It is
structurally unreachable, and it fails the way the OMN-16767 outage failed: the
dispatch reports ``SUCCESS``, the caller keeps its 202, one ERROR line is
logged, the event goes to a DLQ topic nobody watches, and CI stays green in
every repo.

What OMN-16976 added, and why the gate is parametrized.

The same refusal was caught again on 2026-08-29, on a different node and on the
onex-dev *cluster* runtime rather than the .201 compose lane: 32 occurrences in
60 minutes, twice per delegation, on
``HandlerProjectionDelegationInferenceResponse``. Its table is TENANT-classified
too, so it dies at the identical seam. It was invisible for the delegation
reasons above plus one more — ``GET /v1/tenants/me/delegations`` reads Postgres
directly rather than the projection, so a projection layer that has been 100%
dead for weeks produced no customer-visible symptom.

Delegation is 1 of **12** omnimarket contracts declaring ``schema: tenant``, so
this file is parametrized over cases: the seam is what is under gate, not the
node that happened to be diagnosed first.

RESOLVED (OMN-16997, 2026-08-30). The fix ``01261b796`` (#2976, 2026-08-28)
shipped in ``omnibase-infra`` **0.38.15**, and this repo now declares
``omnibase-infra>=0.38.16,<0.39.0``. Both seam rows PASS against the released
wheel, so the strict ``xfail`` tripwire that guarded this gate has been deleted
rather than left as a standing excuse — exactly the action its own reason string
instructed on the first XPASS. This is the automated notice OMN-16976 AC2 asked
for, and it has now fired and been acted on. The gate below is a plain
assertion again: if the tenant-authority seam ever refuses these writes a
second time, these rows go RED directly.

The second tripwire fired too (OMN-17549, 2026-09-02), and it is deleted here
for the same reason. ``_xfail_pending_tenant_registry_grant`` held the
``projection-delegation-write`` row at ``xfail(strict)`` while
``node_projection_delegation``'s OMN-16804 read of ``tenant_registry_mirror``
had no topology TABLE grant. On ``omnibase-infra`` 0.38.15 that row died at
wiring with::

    ValueError: Projection binding 'omninode_runtime_service' principal
    'omninode_runtime' lacks declared read privileges: SELECT on table
    omninode_internal.tenant_registry_mirror

0.38.16 ships the grant (``tenant_registry_mirror`` is in the
``omninode_runtime`` TABLE grant block of every topology instance), so all
three rows XPASS — which under ``strict=True`` is RED, which is exactly the
mechanical signal the marker's own reason string demanded. The marker is
deleted, not renewed.

What 0.38.16 also changes, and why this file gained a fourth gate row.

0.38.16 carries the OMN-17379 fail-closed projection guard. Before it, the
auto-wired projection dispatch callback caught every handler exception, logged
one ERROR line, best-effort-DLQ'd and **returned normally** — and a callback
that returns normally IS an ack, so the offset advanced past an event that
produced no row. That is how ``pr_merged_events`` acknowledged 230 merged PRs
into nothing while its consumer group reported ``Stable / TOTAL-LAG 0``. From
0.38.16 a *write-path* failure (dead connection, insufficient privilege,
missing relation, a wiring bug that denies the handler its adapter) raises
``ProjectionNotMaterializedError`` out of the subscriber callback so the offset
is withheld and the record is redelivered; a *content* failure (a
``ValidationError`` on a malformed payload) still DLQs and advances, because
redelivery can never repair the event.

Nothing in this file asserted that. Every row here is one-sided — it names a
refusal that must not happen — so the whole suite would have stayed green if
0.38.16 had gone back to silently acking a write that produced no row. That is
the same false-green shape the file was written against, one layer down, so
``test_a_write_that_produces_no_row_fails_closed`` asserts the guard directly:
the discard-port write fails, the callback RAISES, nothing lands on the DLQ,
and no terminal is emitted. It fails on 0.38.15, which is why the floor in
``pyproject.toml`` is ``>=0.38.16`` rather than ``>=0.38.15`` (OMN-17549).

What 0.38.18 changes, and why the delegation row now gates a different shape
(OMN-17556).

The ``omnibase-infra`` 0.38.16 -> 0.38.18 bump carries ``350889286``
(OMN-17519, #3136), which added ``_projection_dispatch_owned_elsewhere``. On a
contract declaring two or more handler entries, auto-wiring assigns each
subscribe topic to exactly one entry; an entry assigned none registers a
dispatcher with zero routes and can never be reached in this process. From
0.38.18 such an entry gets ``_make_undispatched_projection_callback`` and NO
projection database, instead of the full callback and a tenant-domain pool.

``projection_delegation`` is the case OMN-17519 names by name: the standalone
``DelegationProjectionRunner`` declares no ``event_model`` and so takes all nine
subscribe topics, and ``HandlerProjectionDelegation`` gets zero. That is not
news to this repo — ``DelegationProjectionRunner``'s own docstring has called
its sibling "the shared-kernel handler that the two-handler dispatch ambiguity
starves of routes" since OMN-15905. What changed is that infra stopped building
a write path for the starved entry, which under ``ONEX_WIRING_STRICT_MODE`` had
been taking the whole boot down on onex-dev.

So this is an infra CONTRACT change adopted here, not an infra regression, and
the two delegation rows are not neutralised: they now assert the shape that
ships, from the typed per-entry fact 0.38.18 exposes for exactly this purpose
(``PreparedWiring.dispatch_is_noop``). A revert of OMN-17519, or an omnimarket
change that gave ``HandlerProjectionDelegation`` routes again, turns both rows
RED.

One consequence is stated rather than hidden: the OMN-17379 fail-closed guard
is now proven in this file by the inference-response row alone, because it is
the only case here whose writer auto-wiring actually dispatches. A second
in-process row would restore the two-contract coverage, and the candidates are
the single-entry tenant-classified projections (``projection_cost_summary``,
``projection_context_roi``, ``projection_dep_health``). It is not added here
because every ``wire_payload`` in this file is copied from a REAL observed
event — the file argues against shape-only fixtures in the comment above
``DELEGATION_PROJECTION_CASE`` — and no observed terminal for those contracts
was available in this session.

Why no existing test caught it.

Every projection test in this repo injects its own database adapter. An
injected adapter has no domain classification, no topology binding and no
tenant enforcement, so it cannot reproduce a refusal that only the REAL
``ProjectionDatabaseOperations`` performs. This suite builds that real adapter
from the real contract and the real topology, which is the only way the seam
gets exercised at all.

What is real here.

Everything except the database server. The real ``contract.yaml`` on disk, the
real ``discover_contracts_from_paths``, the real ``_prepare_handler_wiring``
arm selection for BOTH handlers the contract declares, the real
``MessageDispatchEngine``, the real ``EventBusInmemory``, the real
``ProjectionDatabaseOperations`` with its real domain-classified table
operations, and the real handler classes resolved from the module paths the
contract names. Nothing is mocked, patched or stubbed.

The DSNs point at the discard port. That is deliberate and it is not a
weakening: the refusal under gate happens *before* a connection is opened, so
a reachable server would change nothing about what this proves — it would only
add a Postgres dependency to a merge-gating job, and an integration-marked
test that skips on the merge gate is exactly the silent-skip shape this repo
already refuses (``Integration Silent-Skip Guard``, OMN-14172).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast
from uuid import uuid4

import psycopg2
import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.contracts.subcontracts.model_event_bus_subcontract import (
    ModelEventBusSubcontract,
)
from omnibase_core.models.dispatch.model_dispatch_route import ModelDispatchRoute
from omnibase_core.models.primitives.model_semver import ModelSemVer
from omnibase_core.protocols.event_bus.protocol_event_bus_subscriber import (
    ProtocolEventBusSubscriber,
)
from omnibase_core.services.service_handler_resolver import ServiceHandlerResolver
from omnibase_core.services.service_local_handler_ownership_query import (
    ServiceLocalHandlerOwnershipQuery,
)
from omnibase_infra.errors.error_projection import ProjectionNotMaterializedError
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.protocols import ProtocolEventBusLike
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    PreparedWiring,
    ProjectionDatabaseOperations,
    ProjectionDatabaseTarget,
    _build_projection_db_adapter,
    _prepare_handler_wiring,
    _resolve_projection_database_target,
)
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    EventBusSubcontractWiring,
)
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.runtime.service_dispatch_result_applier import DispatchResultApplier
from omnibase_infra.topology import load_topology_profile
from omnibase_spi.protocols.runtime import ProtocolDispatchEngine

from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_SLUG,
    PROJECTION_TENANT_UUID,
    mock_tenant_registry,
    seed_tenant_registry,
)

# Same placement rationale as tests/chains/test_event_chain_gate.py: in this
# repo `integration` means a REAL Kafka bus, and this gate is broker-free. It
# needs no service of any kind, so it is a plain unit test.
pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

# The platform quarantine sink — where a chain that dies before reaching its
# handler ends up.
QUARANTINE_TOPIC = "onex.dlq.omnibase-infra.quarantine.v1"

_SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "omnimarket" / "nodes"

# Syntactically valid, deliberately unreachable: the discard port. See the
# module docstring — the refusal under gate precedes any connect(), so this
# buys hermeticity without weakening what the gate proves.
_UNREACHABLE_DSN = "postgresql://gate:gate@127.0.0.1:9/gate"

# The original refusal text, observed on either the DLQ or the callback's
# offset-withholding exception. The latter wraps the typed failure cause.
_TENANT_AUTHORITY_REFUSAL = "no cryptographically verified authority"


@dataclass(frozen=True)
class ProjectionChainCase:
    """One projection chain driven end to end through the real dispatch seam.

    Attributes:
        chain_id: pytest id; also the consumer-group node name, so a failure
            names the chain.
        node_dir: directory under ``src/omnimarket/nodes`` whose REAL
            ``contract.yaml`` is discovered and wired.
        entry_topic: the topic the raw wire bytes are published to. It must be
            one the contract actually subscribes to — asserted, not assumed.
        dlq_topic: the contract's own ``event_bus.dlq_topics[0]``, where the
            projection dispatch callback routes an erroring event.
        writer_handler_name: the class that owns this contract's write. For an
            in-process contract it is the class the dispatch must actually
            reach for a row to be possible, so the non-vacuity assertion cannot
            pass on a chain that never entered a writer at all.
        in_process_write_path: whether the SHARED runtime's auto-wiring
            dispatches ``writer_handler_name`` at all. False is the OMN-15905
            dedicated-writer shape, made mechanical by OMN-17519 in
            ``omnibase-infra`` 0.38.18 — see the module docstring.
        topic_owning_entry: on a dedicated-writer contract, the sibling entry
            that auto-wiring assigns every subscribe topic to. ``None`` for an
            in-process contract, where the writer owns its own topics.
        wire_payload: the envelope's ``payload`` as JSON-safe primitives,
            exactly as it arrives off the wire.
    """

    chain_id: str
    node_dir: str
    entry_topic: str
    dlq_topic: str
    writer_handler_name: str
    wire_payload: dict[str, object]
    in_process_write_path: bool = True
    topic_owning_entry: str | None = None

    @property
    def contract_path(self) -> Path:
        return _SRC_ROOT / self.node_dir / "contract.yaml"


# The delegate-skill terminal shape, copied from a REAL terminal observed on
# the .201 dev lane on 2026-08-28 (correlation 78cbeb63-…, qwen3.8, 53/2
# tokens). Using a real terminal matters: `task_type` is distinct from
# `model_name` and the token counts are non-zero, so a row produced from it is
# a positive control for OMN-15533 AC1/AC2 rather than a shape-only fixture.
DELEGATION_PROJECTION_CASE = ProjectionChainCase(
    chain_id="projection-delegation-write",
    node_dir="node_projection_delegation",
    entry_topic="onex.evt.omnimarket.delegate-skill-completed.v1",
    dlq_topic="onex.dlq.omnimarket.projection-delegation-malformed.v1",
    writer_handler_name="DelegationProjectionWriter",
    # OMN-18159 Phase 2 flips this row back to the in-process shape, and the
    # reason the dedicated-writer shape existed is gone rather than worked
    # around. `projection_delegation` used to declare TWO handler entries, and
    # the standalone `DelegationProjectionRunner` (no `event_model`) took every
    # subscribe topic, starving `HandlerProjectionDelegation` of routes -- the
    # runner's own docstring said so. The runner entry is deleted, so the
    # surviving handler owns its own topics and the shared auto-wiring
    # dispatches it, which is what `in_process_write_path` names.
    #
    # This row is therefore the gate on the shape that actually ships after the
    # standalone Deployment is retired (omninode_infra#1355): the contract
    # declares runtime_profiles [tenant-projection] and is carried by the
    # consolidated tenant-domain writer, which is the ONEX runtime under a
    # different profile -- the same auto-wired dispatch this case drives.
    wire_payload={
        "correlation_id": "7a300828-4000-4000-8000-000000000001",
        "session_id": "7a300828-4000-4000-8000-000000000001",
        "status": "completed",
        "task_type": "code_generation",
        "model_name": "qwen3.8",
        "provider": "http://127.0.0.1:9/v1/chat/completions",
        "response_text": "ok",
        "metrics": {"input_tokens": 53, "output_tokens": 2, "total_tokens": 55},
        "duration_ms": 2300,
        "emitted_at": "2026-08-28T00:00:00+00:00",
    },
)


# The inference-response shape, reconstructed from a REAL event the onex-dev
# cluster runtime rejected on 2026-08-29 (OMN-16976). That refusal fired 32
# times in 60 minutes -- twice per delegation, a 100% failure rate -- and every
# one of them was quarantined on this contract's own DLQ topic:
#
#     Projection handler HandlerProjectionDelegationInferenceResponse routed
#     malformed/erroring event to DLQ
#     onex.dlq.omnimarket.projection-delegation-inference-response-malformed.v1:
#     ProjectionTenantContextError: [ONEX_CORE_081_OPERATION_FAILED]
#     Tenant projection has no cryptographically verified authority
#
# Every field here is one ModelInferenceResponseData declares. That model is
# `extra="forbid"`, so an invented key would be rejected as a validation error
# and this row would then be gating payload shape rather than the write seam.
#
# Why this row belongs in this file rather than a ticket comment: delegation is
# 1 of 12 omnimarket contracts declaring `schema: tenant`, and a gate that
# covers only the node that happened to be diagnosed first will not notice the
# other 11 regressing. This second row is the cheapest proof that the seam --
# not the node -- is what is under gate.
INFERENCE_RESPONSE_PROJECTION_CASE = ProjectionChainCase(
    chain_id="projection-delegation-inference-response-write",
    node_dir="node_projection_delegation_inference_response",
    entry_topic="onex.evt.omnibase-infra.inference-response.v1",
    dlq_topic=(
        "onex.dlq.omnimarket.projection-delegation-inference-response-malformed.v1"
    ),
    writer_handler_name="HandlerProjectionDelegationInferenceResponse",
    wire_payload={
        "correlation_id": "7a300828-4000-4000-8000-000000000002",
        "content": "ok",
        "model_used": "qwen3.8",
        "llm_call_id": "chatcmpl-omn16976",
        "latency_ms": 2300,
        "prompt_tokens": 53,
        "completion_tokens": 2,
        "total_tokens": 55,
        "tenant_id": "omninode",
    },
)


# Both rows drive the SAME seam. They are parametrized rather than duplicated so
# that a third tenant-classified projection is one tuple entry, not a new file.
PROJECTION_CHAIN_CASES = (
    DELEGATION_PROJECTION_CASE,
    INFERENCE_RESPONSE_PROJECTION_CASE,
)


@dataclass
class ProjectionChainRun:
    """What one projection chain execution produced, for assertion.

    Attributes:
        prepared: the real ``PreparedWiring`` for every handler the contract
            declares, in declaration order.
        handlers_entered: handler class names the real dispatch actually
            invoked, read out of the runtime's own log lines.
        dlq_failure_reasons: ``failure_reason`` of every envelope the dispatch
            routed to the contract's own DLQ topic.
        quarantine_messages: raw bytes of everything that reached the platform
            quarantine sink.
        terminal_messages: raw bytes published on the contract's terminal
            topic. OMN-13360 gates that terminal on ``rows_upserted >= 1``, so
            an empty tuple is the correct outcome for a failed write.
        not_materialized_failures: the ``ProjectionNotMaterializedError``
            messages that escaped the subscriber callback (OMN-17379). Read
            from the exception the in-memory bus records when a callback
            raises, so this is an observation of the real consume boundary
            rather than an injected spy. Non-empty means the offset was
            withheld; empty means the callback returned normally, which IS an
            ack.
    """

    prepared: tuple[PreparedWiring, ...]
    handlers_entered: tuple[str, ...]
    dlq_failure_reasons: tuple[str, ...]
    quarantine_messages: tuple[bytes, ...]
    terminal_messages: tuple[bytes, ...]
    not_materialized_failures: tuple[str, ...]


def _bind_unreachable_dsns(
    case: ProjectionChainCase,
    contract: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Point every DSN the contract's topology bindings require at the discard port.

    The env var NAMES are read out of the resolved topology rather than
    hardcoded, so a topology rename cannot silently turn this gate into a
    ValueError about missing bindings and thereby stop testing the seam.
    """
    db_io = getattr(contract, "db_io", None)
    assert db_io is not None, (
        f"[{case.chain_id}] the contract declares no db_io — this gate is for "
        f"projection chains whose terminal is a durable row"
    )
    target = _resolve_projection_database_target(
        db_io.db_tables, load_topology_profile("local")
    )
    for binding in target.bindings:
        monkeypatch.setenv(binding.dsn_env, _UNREACHABLE_DSN)


async def _run_projection_chain(
    case: ProjectionChainCase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    *,
    db_adapter: object | None = None,
) -> ProjectionChainRun:
    """Drive one projection chain end to end from the REAL contract on disk.

    ``db_adapter`` replaces ONLY the DSN-resolving adapter the dispatch callback
    builds per message, so a row-level outcome (a refused attribution, a landed
    row) is observable without a Postgres server. Everything upstream of that
    adapter, the contract, topology, wiring, dispatch and handler, stays real.

    Both handlers the contract declares are prepared and registered, in
    declaration order, exactly as the kernel's own contract-wiring loop does.
    Registering only the first would test a wiring this runtime never builds.
    """
    assert case.contract_path.exists(), (
        f"[{case.chain_id}] contract not found at {case.contract_path} — the "
        f"node was renamed or removed and this gate row is stale"
    )

    manifest = discover_contracts_from_paths([case.contract_path])
    assert not manifest.errors, (
        f"[{case.chain_id}] the REAL contract failed to parse: {manifest.errors}"
    )
    assert len(manifest.contracts) == 1
    contract = manifest.contracts[0]
    assert contract.handler_routing is not None, (
        f"[{case.chain_id}] contract declares no handler_routing"
    )
    assert case.entry_topic in contract.event_bus.subscribe_topics, (
        f"[{case.chain_id}] {case.entry_topic} is not in the contract's "
        f"subscribe_topics — this gate row would prove nothing about the "
        f"chain the runtime actually wires"
    )

    # OMN-21288: the composed runtime writer resolves its pools from the
    # topology profile, as the dedicated writer did.
    monkeypatch.setenv("ONEX_DATABASE_TOPOLOGY_PROFILE", "local")
    _bind_unreachable_dsns(case, contract, monkeypatch)
    if db_adapter is not None:
        monkeypatch.setattr(
            "omnibase_infra.runtime.auto_wiring.handler_wiring"
            "._build_projection_db_adapter",
            lambda *_args, **_kwargs: db_adapter,
        )

    bus = EventBusInmemory(environment="chain-gate", group="chain-gate")
    await bus.start()

    dlq_messages: list[bytes] = []
    quarantine_messages: list[bytes] = []
    terminal_messages: list[bytes] = []

    async def _collect_dlq(message: object) -> None:
        dlq_messages.append(cast("bytes", getattr(message, "value", b"")))

    async def _collect_quarantine(message: object) -> None:
        quarantine_messages.append(cast("bytes", getattr(message, "value", b"")))

    async def _collect_terminal(message: object) -> None:
        terminal_messages.append(cast("bytes", getattr(message, "value", b"")))

    terminal_topic = contract.event_bus.publish_topics[0]
    await bus.subscribe(
        case.dlq_topic,
        on_message=_collect_dlq,
        group_id=f"chain-gate-dlq-{case.chain_id}",
    )
    await bus.subscribe(
        QUARANTINE_TOPIC,
        on_message=_collect_quarantine,
        group_id=f"chain-gate-quarantine-{case.chain_id}",
    )
    await bus.subscribe(
        terminal_topic,
        on_message=_collect_terminal,
        group_id=f"chain-gate-terminal-{case.chain_id}",
    )

    engine = MessageDispatchEngine()

    # ---- THE SEAM UNDER GATE: real arm selection from the real contract ----
    prepared_wirings: list[PreparedWiring] = []
    for entry in contract.handler_routing.handlers:
        # OMN-21288: a topic-scoped entry is wired only for its own topic, as
        # the runtime does; the case publishes to one entry topic.
        if entry.topic is not None and entry.topic != case.entry_topic:
            continue
        prepared = _prepare_handler_wiring(
            contract=contract,
            entry=entry,
            dispatch_engine=engine,
            resolver=ServiceHandlerResolver(),
            ownership_query=ServiceLocalHandlerOwnershipQuery(
                local_node_names=frozenset({contract.name})
            ),
            event_bus=bus,
            container=ModelONEXContainer(),
            # The REAL checked-in topology. A contract that declares db_io is
            # refused outright without one.
            topology=load_topology_profile("local"),
        )
        prepared_wirings.append(prepared)
        engine.register_dispatcher(
            dispatcher_id=prepared.dispatcher_id,
            dispatcher=prepared.dispatcher,
            category=prepared.category,
            message_types=prepared.message_types,
        )
        engine.register_route(
            ModelDispatchRoute(
                route_id=f"{case.chain_id}-{entry.operation}",
                topic_pattern=case.entry_topic,
                message_category=prepared.category,
                # NOTE: the field is ``handler_id``, not ``dispatcher_id``.
                handler_id=prepared.dispatcher_id,
            )
        )
    engine.freeze()

    applier = DispatchResultApplier(
        event_bus=cast("ProtocolEventBusLike", bus),
        output_topic=terminal_topic,
        output_topic_map={},
        allowed_output_topics=(terminal_topic,),
    )

    wiring = EventBusSubcontractWiring(
        event_bus=cast("ProtocolEventBusSubscriber", bus),
        dispatch_engine=cast("ProtocolDispatchEngine", engine),
        environment="chain-gate",
        node_name=case.chain_id,
        service="omnimarket",
        version="v1",
        result_applier=applier,
    )
    # Only ``subscribe_topics`` is passed, which is what the subcontract is for
    # and what the kernel's own wiring uses it for. The publish side is already
    # carried by the DispatchResultApplier above, built from
    # ``contract.event_bus.publish_topics`` exactly as service_kernel builds it.
    #
    # OMN-16976: this is not cosmetic. Declaring the publish side here as well
    # would make the harness reject a contract the runtime accepts.
    # ``node_projection_delegation_inference_response`` publishes
    # ``onex.snapshot.projection.delegation.inference-response-text.v1``, which
    # ``ModelEventBusSubcontract`` refuses outright — its topic validator
    # demands exactly 5 segments (onex.kind.producer.event-name.version) and a
    # snapshot topic has 6. The kernel never routes that topic through this
    # model (it goes straight into DispatchResultApplier), so the contract is
    # live and working; a harness that validated it here would fail for a
    # reason production never encounters, and would have masked the tenant-seam
    # refusal this file exists to gate.
    await wiring.wire_subscriptions(
        ModelEventBusSubcontract(
            version=ModelSemVer(major=1, minor=0, patch=0),
            subscribe_topics=[case.entry_topic],
        ),
        case.chain_id,
    )

    # ---- The wire message, exactly as Kafka delivers it: raw JSON bytes ----
    with caplog.at_level("DEBUG", logger="omnibase_infra.runtime.auto_wiring"):
        await bus.publish(
            case.entry_topic,
            key=None,
            value=json.dumps(
                {
                    "payload": case.wire_payload,
                    "event_type": case.entry_topic,
                    "correlation_id": str(uuid4()),
                    "source_tool": "chain-gate",
                }
            ).encode("utf-8"),
        )
        await wiring.cleanup()

    await bus.close()

    # The runtime names the handler it invoked in every projection-dispatch log
    # line it emits (completed, wrote-zero-rows, and both error branches). That
    # is a real observation of the real dispatch, not an injected spy.
    handlers_entered = tuple(
        sorted(
            {
                name
                for name in {w.handler_name for w in prepared_wirings}
                for record in caplog.records
                if f"handler={name}" in record.getMessage()
            }
        )
    )

    failure_reasons: list[str] = []
    for raw in dlq_messages:
        try:
            failure_reasons.append(str(json.loads(raw).get("failure_reason", "")))
        except (ValueError, AttributeError):
            failure_reasons.append(raw.decode("utf-8", errors="replace"))

    # OMN-17379's whole mechanism is that the subscriber callback RAISES
    # instead of returning, because a callback that returns normally is an ack
    # and the offset advances past an event that produced no row. The in-memory
    # bus records a raising callback with ``logger.exception``, so the
    # exception object itself is on the log record — the raise is observed at
    # the real consume boundary, not inferred from a message string.
    not_materialized = tuple(
        str(record.exc_info[1])
        for record in caplog.records
        if record.exc_info is not None
        and isinstance(record.exc_info[1], ProjectionNotMaterializedError)
    )

    return ProjectionChainRun(
        prepared=tuple(prepared_wirings),
        handlers_entered=handlers_entered,
        dlq_failure_reasons=tuple(failure_reasons),
        quarantine_messages=tuple(quarantine_messages),
        terminal_messages=tuple(terminal_messages),
        not_materialized_failures=not_materialized,
    )


@pytest.mark.parametrize("case", PROJECTION_CHAIN_CASES, ids=lambda case: case.chain_id)
async def test_wiring_does_not_quarantine_the_projection_handlers(
    case: ProjectionChainCase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No handler the contract declares may be quarantined before dispatch.

    A quarantined handler consumes offsets and drops every event, which is how
    OMN-16767 hid behind green CI. This is the cheapest half of the gate and
    it must never be allowed to regress.
    """
    run = await _run_projection_chain(case, monkeypatch, caplog)

    quarantined = [
        (w.handler_name, w.quarantine_reason, w.quarantine_detail)
        for w in run.prepared
        if w.quarantine_reason is not None
    ]
    assert not quarantined, (
        f"[{case.chain_id}] wiring quarantined "
        f"{len(quarantined)} handler(s) before a single message was "
        f"dispatched: {quarantined}"
    )
    assert not run.quarantine_messages, (
        f"[{case.chain_id}] "
        f"{len(run.quarantine_messages)} message(s) landed in "
        f"{QUARANTINE_TOPIC} — the chain died before reaching its handler"
    )


@pytest.mark.parametrize("case", PROJECTION_CHAIN_CASES, ids=lambda case: case.chain_id)
async def test_delegate_skill_terminal_reaches_the_projection_writer(
    case: ProjectionChainCase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The writing handler must actually be entered by the real dispatch.

    This is the non-vacuity control for the seam assertion below: a gate that
    only says "no tenant-authority refusal happened" would pass trivially on a
    chain that never reached a writer at all. It also pins the three hops that
    DO work today — subscription, topic addressing, payload matching — so a
    future regression in any of them is attributed correctly instead of being
    re-diagnosed as the write-seam defect.

    On a DEDICATED-WRITER contract (``in_process_write_path=False``) the same
    question has the opposite correct answer, and it is asserted just as
    strictly. OMN-17519 made "this entry is never dispatched here" a typed
    per-entry fact — ``PreparedWiring.dispatch_is_noop`` — so the shape is read
    off the real wiring rather than inferred from the absence of a log line,
    which is what would let a genuine wiring regression pass as the sanctioned
    pattern.
    """
    run = await _run_projection_chain(case, monkeypatch, caplog)

    if not case.in_process_write_path:
        by_name = {w.handler_name: w for w in run.prepared}
        writer = by_name.get(case.writer_handler_name)
        assert writer is not None, (
            f"[{case.chain_id}] the contract no longer declares "
            f"{case.writer_handler_name}; prepared entries: {sorted(by_name)}"
        )
        assert writer.dispatch_is_noop, (
            f"[{case.chain_id}] {case.writer_handler_name} is now dispatched "
            f"in the shared runtime. The OMN-15905 dedicated-writer separation "
            f"has been undone, or infra reverted OMN-17519 — either way this "
            f"process would open a tenant-domain database for rows the "
            f"dedicated writer owns, which is the OMN-17519 boot failure."
        )
        unreachable_detail = (
            f"[{case.chain_id}] {case.writer_handler_name} was assigned routes "
            f"{writer.route_ids} — a no-op dispatcher that CAN be reached "
            f"silently swallows events"
        )
        assert not writer.routes, unreachable_detail
        assert not writer.route_ids, unreachable_detail
        owner = by_name.get(str(case.topic_owning_entry))
        assert owner is not None, (
            f"[{case.chain_id}] the declared topic owner "
            f"{case.topic_owning_entry} is not among the prepared entries: "
            f"{sorted(by_name)}"
        )
        assert case.writer_handler_name not in run.handlers_entered, (
            f"[{case.chain_id}] {case.writer_handler_name} was entered by the "
            f"real dispatch despite being wired as a no-op — the "
            f"undispatchable-entry warning is now the only thing standing "
            f"between a starved handler and a silent write of nothing"
        )
        assert str(case.topic_owning_entry) in run.handlers_entered, (
            f"[{case.chain_id}] neither entry was reached. Handlers observed: "
            f"{run.handlers_entered or '(none)'}. The contract is orphaned in "
            f"this process, which is a defect and NOT the OMN-15905 pattern."
        )
        return

    assert case.writer_handler_name in run.handlers_entered, (
        f"[{case.chain_id}] the real dispatch never entered "
        f"{case.writer_handler_name}. Handlers observed: "
        f"{run.handlers_entered or '(none)'}. A row is impossible if the "
        f"writing handler is never invoked — check subscription wiring, the "
        f"_event_type derived from the topic, and payload-type matching "
        f"before looking at the database."
    )


@pytest.mark.parametrize("case", PROJECTION_CHAIN_CASES, ids=lambda case: case.chain_id)
async def test_the_projection_write_is_not_refused_at_the_tenant_authority_seam(
    case: ProjectionChainCase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A delegation terminal must reach the database, not die before it.

    The assertion is deliberately one-sided — it names the refusal, not the
    success. A row cannot be asserted here without a Postgres server, and an
    integration-marked test that skips on the merge gate would not be a gate
    at all. What CAN be proven with no server is that the event is not refused
    *before* a connection is ever opened, which is exactly the defect: the
    chain never gets as far as the database to fail there.

    Consequences of this being RED, so nobody has to re-derive them:

    * `omnidash_analytics.delegation_events` stays at zero rows on every lane;
    * the `projection-delegation-applied.v1` terminal never fires, because
      OMN-13360 gates it on `rows_upserted >= 1`;
    * the dashboard's delegation surfaces and the `event_sessions` branch of
      `projection_delegation_savings` have no input;
    * OMN-15533 AC1/AC2 have no positive control to assert against;
    * for the inference-response row: `projection_delegation_inference_response_text`
      stays empty, the `inference-response-text.v1` snapshot the dashboard's
      DelegationModelOutputWidget subscribes to is never published, and the
      failure is masked from customers because `GET /v1/tenants/me/delegations`
      reads Postgres directly instead of the projection (OMN-16976).
    """
    run = await _run_projection_chain(case, monkeypatch, caplog)

    # Write failures now escape the callback instead of being DLQ'd. Checking
    # only the DLQ would accept the original authority defect on that path.
    refusals = [
        reason
        for reason in (*run.dlq_failure_reasons, *run.not_materialized_failures)
        if _TENANT_AUTHORITY_REFUSAL in reason
        or "ProjectionTenantContextError" in reason
    ]
    assert not refusals, (
        f"[{case.chain_id}] the projection write was refused before reaching "
        f"the database: {refusals}. Neither a DLQ nor an offset-withholding "
        f"failure may make tenant attribution depend on a bound authority "
        f"(OMN-16831)."
    )


@pytest.mark.parametrize("case", PROJECTION_CHAIN_CASES, ids=lambda case: case.chain_id)
async def test_a_write_that_produces_no_row_fails_closed(
    case: ProjectionChainCase,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A write-path failure must raise, not ack (OMN-17379).

    Every other row in this file is one-sided: it names a refusal that must not
    happen. None of them can tell a projection that wrote a row from one that
    consumed the event, wrote nothing, logged one ERROR line and returned — and
    a dispatch callback that returns normally IS an ack, so the offset advances
    and the fact is gone from the projection forever. That is not hypothetical:
    ``pr_merged_events`` acknowledged 230 merged PRs into nothing while its
    consumer group reported ``Stable / TOTAL-LAG 0 / CURRENT-OFFSET == LOG-END``
    (OMN-17379), and every external surface stayed green for 24 days.

    The DSNs point at the discard port, so the write here is *guaranteed* to
    fail. That is what makes this row a gate rather than a smoke test: the only
    question it asks is what the runtime does with a guaranteed write failure.

    Three things are asserted together, because any one of them alone can be
    satisfied by the silent-ack shape:

    1. ``ProjectionNotMaterializedError`` escaped the subscriber callback. This
       is the offset-withholding mechanism itself — ``EventBusKafka``
       classifies that type as offset-unsafe unconditionally and rewinds to the
       failed message's own offset, which is the only action that works under
       ``enable_auto_commit=True``.
    2. Nothing landed on the contract's DLQ topic. DLQ-and-advance is correct
       for a CONTENT failure (a malformed payload redelivery can never repair)
       and wrong for a WRITE-PATH failure (the event is valid and still owed a
       row). An ``OperationalError`` on connect is unambiguously the latter, so
       a DLQ record here would mean the pre-0.38.16 classification is back.
    3. No terminal was emitted. OMN-13360 gates
       ``projection-delegation-applied.v1`` on ``rows_upserted >= 1``; a
       terminal for a chain that wrote nothing would tell every downstream
       consumer the projection succeeded.

    This row is the reason ``pyproject.toml`` floors ``omnibase-infra`` at
    0.38.16 rather than 0.38.15: 0.38.15 has no guard to assert, so this test
    goes RED on it. A relock that dropped back to the permissive release could
    not pass this file, which is the point — the incompatibility is asserted
    instead of being carried as a silently-permissive lock (OMN-17549).

    A DEDICATED-WRITER contract (``in_process_write_path=False``) owes this
    process no row at all, so there is no write here to fail closed and the
    OMN-17379 guard is not the property under gate. The property that IS under
    gate is the other half of the same doctrine, and it is the one an
    undispatchable entry can still get wrong: having written nothing, the
    shared runtime must CLAIM nothing. A terminal or a DLQ record from a no-op
    dispatcher is a false statement about a row the dedicated writer still
    owns, and it is exactly the false-green shape this file exists to catch —
    OMN-13360's terminal gate read from the wrong side.
    """
    run = await _run_projection_chain(case, monkeypatch, caplog)

    if not case.in_process_write_path:
        assert case.writer_handler_name not in run.handlers_entered
        assert not run.terminal_messages, (
            f"[{case.chain_id}] {len(run.terminal_messages)} terminal event(s) "
            f"were published by a process whose auto-wiring dispatches this "
            f"contract's writer NOWHERE. Every downstream consumer is told a "
            f"projection succeeded that this process never even attempted; the "
            f"row is owed by the dedicated "
            f"{case.topic_owning_entry} writer deployment (OMN-15905)."
        )
        assert not run.dlq_failure_reasons, (
            f"[{case.chain_id}] a no-op dispatcher routed the event to "
            f"{case.dlq_topic}: {run.dlq_failure_reasons}. DLQ-and-advance "
            f"declares the event unfixable by redelivery, which this process "
            f"is in no position to judge — it did not run the write path."
        )
        assert not run.quarantine_messages, (
            f"[{case.chain_id}] {len(run.quarantine_messages)} message(s) "
            f"reached {QUARANTINE_TOPIC} from a no-op dispatch path"
        )
        return

    assert case.writer_handler_name in run.handlers_entered, (
        f"[{case.chain_id}] the real dispatch never entered "
        f"{case.writer_handler_name}, so this row proves nothing about what the "
        f"runtime does with a failed write. Fix the wiring assertions above "
        f"before reading this one."
    )
    assert run.not_materialized_failures, (
        f"[{case.chain_id}] the write to the discard port failed and the "
        f"subscriber callback returned NORMALLY — that is an ack. The offset "
        f"advances past an event that produced no row, the projection silently "
        f"loses the fact, and the consumer group still reports lag 0. "
        f"omnibase-infra must raise ProjectionNotMaterializedError out of the "
        f"projection dispatch callback for a write-path failure (OMN-17379). "
        f"DLQ reasons observed: {run.dlq_failure_reasons or '(none)'}."
    )
    assert not run.dlq_failure_reasons, (
        f"[{case.chain_id}] a write-path failure was routed to "
        f"{case.dlq_topic} and the callback returned: "
        f"{run.dlq_failure_reasons}. DLQ-and-advance is correct only for a "
        f"CONTENT failure the event itself causes. A connection failure is the "
        f"RUNTIME's defect — the event is valid and still owed a row, so the "
        f"offset must be withheld and the record redelivered (OMN-17379)."
    )
    assert not run.terminal_messages, (
        f"[{case.chain_id}] {len(run.terminal_messages)} terminal event(s) "
        f"were published for a chain that wrote zero rows. OMN-13360 gates the "
        f"terminal on rows_upserted >= 1; emitting one here tells every "
        f"downstream consumer a projection succeeded when it materialized "
        f"nothing."
    )


def _tenant_relation_cases() -> list[tuple[str, ProjectionDatabaseTarget, str, str]]:
    """Enumerate the registry's tenant read/write seams from real topology.

    Contracts now declare the physical ``public`` schema, so a literal search
    for ``schema: tenant`` misses the affected relations. Resolve the domain
    instead, including read-only declarations and both write entry points.
    """
    manifest = discover_contracts_from_paths(sorted(_SRC_ROOT.glob("*/contract.yaml")))
    assert not manifest.errors, manifest.errors
    topology = load_topology_profile("local")
    cases: list[tuple[str, ProjectionDatabaseTarget, str, str]] = []
    for contract in manifest.contracts:
        if contract.db_io is None or not contract.db_io.db_tables:
            continue
        target = _resolve_projection_database_target(contract.db_io.db_tables, topology)
        for table_target in target.table_targets:
            if table_target.domain.value != "TENANT":
                continue
            table = table_target.table
            operations = []
            if table.access in {"write", "read_write"}:
                operations.extend(("upsert", "upsert_returning"))
            if table.access in {"read", "read_write"}:
                operations.append("query")
            for operation in operations:
                case_id = f"{contract.name}-{table.name}-{operation}"
                cases.append((case_id, target, table.name, operation))
    assert cases, "the tenant-domain registry gate must cover at least one relation"
    return cases


def _tenant_relation_operations() -> list[object]:
    return [
        pytest.param(target, table, operation, id=case_id)
        for case_id, target, table, operation in _tenant_relation_cases()
    ]


def test_the_enumeration_names_every_delegation_relation_by_domain() -> None:
    """The gate's enumeration is resolved from topology, so name what it must hold.

    OMN-16831 AC5 asks which relations a tenant refusal can reach. The
    enumeration above answers it only if it actually lists them: a resolver that
    quietly dropped ``delegation_events`` would leave the parametrized gate green
    over everything else. Pin the four delegation relations the ticket names as
    TENANT domain with the operations their declared access implies, and the one
    it names as OMNINODE_INTERNAL as absent.
    """
    enumerated = {case_id for case_id, _, _, _ in _tenant_relation_cases()}
    expected = {
        "projection_delegation-delegation_events-upsert",
        "projection_delegation-delegation_events-upsert_returning",
        "projection_delegation-delegation_events-query",
        "projection_delegation-delegation_shadow_comparisons-upsert",
        "projection_delegation-delegation_shadow_comparisons-upsert_returning",
        "projection_delegation-delegation_judge_verdict_events-upsert",
        "projection_delegation-delegation_judge_verdict_events-upsert_returning",
        "projection_delegation-delegation_budget_state-upsert",
        "projection_delegation-delegation_budget_state-upsert_returning",
        "projection_delegation-delegation_budget_state-query",
    }
    missing = expected - enumerated
    assert not missing, (
        f"the tenant-relation enumeration dropped {sorted(missing)}; the "
        f"parametrized gate no longer covers a relation OMN-16831 names"
    )
    internal = {item for item in enumerated if "-generation_events-" in item}
    assert not internal, (
        f"generation_events is OMNINODE_INTERNAL and must not be enumerated as a "
        f"tenant relation: {sorted(internal)}"
    )


@pytest.mark.parametrize(
    ("target", "table", "operation"), _tenant_relation_operations()
)
async def test_every_tenant_relation_reaches_sql_without_bound_authority(
    target: ProjectionDatabaseTarget, table: str, operation: str
) -> None:
    """Attribution reaches connect; an authority is never a precondition.

    This covers the common mechanism across the registry, not deployed schema
    or grant health. No adapter or connection is injected: the real adapter
    must reach the discard port and fail with the driver's connection error.
    An authority refusal, undeclared access, or domain mismatch fails here.
    """
    adapter = cast(
        "ProjectionDatabaseOperations",
        _build_projection_db_adapter(
            {binding.binding_ref: _UNREACHABLE_DSN for binding in target.bindings},
            target,
            None,
            None,
        ),
    )
    tenant_id = str(uuid4())
    row: dict[str, object] = {"correlation_id": str(uuid4()), "tenant_id": tenant_id}
    try:
        if operation == "query":
            with pytest.raises(psycopg2.OperationalError):
                adapter.query(table, {"tenant_id": tenant_id})
        elif operation == "upsert_returning":
            with pytest.raises(psycopg2.OperationalError):
                adapter.upsert_returning(table, "correlation_id", row)
        else:
            assert operation == "upsert"
            with pytest.raises(psycopg2.OperationalError):
                adapter.upsert(table, "correlation_id", row)
    finally:
        adapter.close()


def _delegation_row_adapter(tmp_path: Path) -> SqliteDatabaseAdapter:
    """A real SQLite store seeded with the tenant registry the writer resolves against."""
    adapter = SqliteDatabaseAdapter(tmp_path / "delegation.sqlite")
    seed_tenant_registry(adapter)
    return adapter


class _RecordingStore:
    """An async store the composed runtime writer's pool is replaced by.

    OMN-21288: the writer opens its own topology-bound pool, so the sync SQLite
    adapter can no longer stand in for it. This answers only the tenant mirror
    lookup and records every statement the writer runs.
    """

    def __init__(self) -> None:
        self.statements: list[tuple[str, tuple[object, ...], object]] = []
        mock_tenant_registry(self)

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def execute(
        self, sql: str, *args: object, tenant: object = None, **_kw: object
    ) -> list[dict[str, object]]:
        self.statements.append((" ".join(sql.split()), args, tenant))
        return [{"tenant_id": str(PROJECTION_TENANT_UUID)}]

    def writes_to(self, table: str) -> list[tuple[str, tuple[object, ...], object]]:
        return [
            row
            for row in self.statements
            if row[0].upper().startswith("INSERT") and table in row[0]
        ]


def _bind_recording_store(
    monkeypatch: pytest.MonkeyPatch, store: _RecordingStore
) -> None:
    from omnimarket.projection.runner import BaseProjectionRunner

    async def connect(self: BaseProjectionRunner) -> None:
        self._db = store

    async def publish(self: BaseProjectionRunner, *_a: object, **_k: object) -> bool:
        return True

    monkeypatch.setattr(BaseProjectionRunner, "_connect_standalone_databases", connect)
    monkeypatch.setattr(BaseProjectionRunner, "publish_snapshot_delta", publish)


@pytest.mark.parametrize(
    ("status", "input_tokens", "output_tokens", "failure_cause"),
    [
        pytest.param("completed", 298, 59, None, id="success"),
        pytest.param("failed", 363, 6, "quality_gate_refused", id="quality-refused"),
    ],
)
async def test_a_tenant_refusal_on_the_projection_write_fails_the_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    status: str,
    input_tokens: int,
    output_tokens: int,
    failure_cause: str | None,
) -> None:
    """A refused attribution is a failed dispatch, never one ERROR line and an ack (OMN-16831 AC4).

    OMN-16831 hid for four weeks because the tenant refusal was logged once and
    the callback returned. The fail-closed row above proves that for a CONNECTION
    failure; it cannot tell a tenant refusal from one, and the classifier that
    separates them (a content failure DLQs and acks, anything else withholds the
    offset) is a different branch. This row drives the real terminal, with the
    tenant the producer recorded removed, into a store that DOES answer, so the
    only refusal available is the writer's own ``TenantRequiredError``
    (OMN-20651), and asserts the four observable halves together:

    1. the callback raised ``ProjectionNotMaterializedError`` wrapping that
       typed refusal, so the offset is withheld;
    2. nothing landed on the contract's DLQ topic (DLQ-and-advance is the ack);
    3. no ``projection-delegation-applied`` terminal was published;
    4. the store holds zero rows for the correlation, and the paired positive
       control, the same terminal carrying a registered tenant, lands exactly
       one, so a zero cannot be a store that refuses everything. Its token
       counts, ticket, lane, outcome, score and tenant match the terminal on
       both the success and quality-refused paths observed in the lab.
    """
    unattributed = {
        key: value
        for key, value in DELEGATION_PROJECTION_CASE.wire_payload.items()
        if key != "tenant_id"
    }
    unattributed.update(
        status=status,
        metrics={
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
        },
        ticket_id="OMN-16831",
        caller_lane="rem-16831",
        quality_gate_passed=status == "completed",
        actual_score=1.0 if status == "completed" else 0.0,
        terminal_failure_cause=failure_cause,
    )
    terminal_case = replace(
        DELEGATION_PROJECTION_CASE,
        entry_topic=f"onex.evt.omnimarket.delegate-skill-{status}.v1",
        wire_payload=unattributed,
    )
    refused_db = _RecordingStore()
    _bind_recording_store(monkeypatch, refused_db)
    correlation = str(unattributed["correlation_id"])

    refused = await _run_projection_chain(terminal_case, monkeypatch, caplog)

    assert DELEGATION_PROJECTION_CASE.writer_handler_name in refused.handlers_entered
    assert any(
        "TenantRequiredError" in failure
        for failure in refused.not_materialized_failures
    ), (
        f"an unattributed terminal's tenant refusal did not fail the dispatch. "
        f"Offset-withholding failures: {refused.not_materialized_failures or '(none)'}; "
        f"DLQ reasons: {refused.dlq_failure_reasons or '(none)'}. A refusal the "
        f"callback swallows is a 202 to the caller with zero rows (OMN-16831 AC4)."
    )
    assert not refused.dlq_failure_reasons, refused.dlq_failure_reasons
    assert not refused.terminal_messages
    assert refused_db.writes_to("delegation_events") == []

    caplog.clear()
    tenant = PROJECTION_TENANT_SLUG
    attributed_db = _RecordingStore()
    _bind_recording_store(monkeypatch, attributed_db)
    attributed = await _run_projection_chain(
        replace(
            terminal_case,
            wire_payload={**unattributed, "tenant_id": tenant},
        ),
        monkeypatch,
        caplog,
    )

    assert not attributed.not_materialized_failures, (
        attributed.not_materialized_failures
    )
    writes = attributed_db.writes_to("delegation_events")
    assert len(writes) == 1, attributed_db.statements
    assert correlation in {str(arg) for arg in writes[0][1]}
    assert str(PROJECTION_TENANT_UUID) in {str(arg) for arg in writes[0][1]}
    assert not attributed.dlq_failure_reasons
    assert not attributed.quarantine_messages
    assert attributed.terminal_messages
