# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27599 AC1 and AC2: a delegation answered by the user's own machine, and its offline end.

The machine pulls its request through the batch pull door and answers on the bus; the handler reads the bus and says what
became of the call. The bus is the runtime's in-memory one and the reader is the one the runtime registers.

First drafted by a local model through `onex delegate` (run 5a718c92-e672-462f-b32a-93c7e0090ed5), then rewritten
against the real fixtures.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.models.model_gateway_tenant import ModelVerifiedClaims
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_INFERENCE_REQUEST,
    TOPIC_ID_INFERENCE_RESPONSE,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import OverlayBindings
from omnimarket.nodes.node_gateway_batch_pull_effect.handlers.handler_gateway_batch_pull import (
    HandlerGatewayBatchPull,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.models.model_own_machine import (
    ModelOwnMachineCall,
    ModelOwnMachineOutcome,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.runtime_sessions import (
    SessionRuntimeDirectory,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2, make_overlay
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    SETTINGS,
    Bus,
    attached_bus,
    door,
    pull,
)

MACHINE = "edge-1"
LIMIT_S = 30.0


def _handler(bus: Bus) -> HandlerGatewayBatchPull:
    """The handler as the runtime builds it, over the bus the cloud writes to."""
    reader = bind_bus_record_reader(bus.event_bus)
    return HandlerGatewayBatchPull(
        settings=SETTINGS,
        bindings=OverlayBindings(make_overlay()),
        reader=reader,
        runtimes=SessionRuntimeDirectory(
            reader, topic=SETTINGS.session_topic, window_s=SETTINGS.attached_window_s
        ),
    )


def _call(correlation_id: UUID, *, started_at: datetime) -> ModelOwnMachineCall:
    return ModelOwnMachineCall(
        claims=ModelVerifiedClaims(
            tenant_id=T1,
            tenant_slug="a",
            subject="client-1",
            issuer="gateway",
            expires_at_epoch=4_000_000_000,
        ),
        runtime_id=MACHINE,
        correlation_id=correlation_id,
        started_at=started_at,
        time_limit_s=LIMIT_S,
    )


async def _respond(
    bus: Bus, correlation_id: UUID, tenant_id: str, **fields: object
) -> None:
    """One inference response on the tenant's wire topic, as a machine sends it through the ingest door."""
    payload = {
        "correlation_id": str(correlation_id),
        "content": "done",
        "model_used": "my-local-model",
        "route": "own-machine",
        "provider": MACHINE,
        **fields,
    }
    envelope = {"correlation_id": str(correlation_id), "payload": payload}
    await bus.send(
        tenant_id,
        json.dumps(envelope).encode(),
        to=None,
        topic=TOPIC_ID_INFERENCE_RESPONSE,
    )


async def _answer(
    bus: Bus, correlation_id: UUID, *, tenant_id: str = T1, **fields: object
) -> None:
    await _respond(
        bus,
        correlation_id,
        tenant_id,
        prompt_tokens=120,
        completion_tokens=45,
        total_tokens=165,
        **fields,
    )


async def _outcome(
    bus: Bus, correlation_id: UUID, started: datetime, seconds: float
) -> ModelOwnMachineOutcome:
    return await _handler(bus).own_machine_outcome(
        _call(correlation_id, started_at=started),
        now=started + timedelta(seconds=seconds),
    )


async def test_delegation_answered_by_own_machine_receipt_names_model_machine_and_tokens() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()
    await bus.send(T1, b'{"prompt":"hi"}', to=MACHINE, topic=TOPIC_ID_INFERENCE_REQUEST)

    delivered = await pull(await door(bus))
    assert delivered.status == 200
    assert delivered.body["records"][0]["topic"] == TOPIC_ID_INFERENCE_REQUEST

    await _answer(bus, cid)
    outcome = await _outcome(bus, cid, started, 5)

    assert (outcome.status, outcome.error) == ("answered", None)
    assert outcome.model == "my-local-model"
    assert outcome.machine == MACHINE
    assert (
        outcome.prompt_tokens,
        outcome.completion_tokens,
        outcome.total_tokens,
    ) == (120, 45, 165)


async def test_delegation_answered_by_own_machine_still_holds_when_the_machine_leaves_after() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()
    await _answer(bus, cid)
    await bus.session(T1, MACHINE, "DETACHED")

    outcome = await _outcome(bus, cid, started, 5)

    assert (outcome.status, outcome.machine) == ("answered", MACHINE)


async def test_own_machine_offline_ends_named_when_it_drops_before_answering() -> None:
    bus = await attached_bus()
    started = datetime.now(UTC)
    await bus.session(T1, MACHINE, "DETACHED")
    seconds = 3.0

    outcome = await _outcome(bus, uuid4(), started, seconds)

    assert (outcome.status, outcome.error) == ("failed", "own-machine-offline")
    assert outcome.model is None
    assert outcome.total_tokens is None
    assert seconds < LIMIT_S  # named inside the time limit, not at its end


async def test_own_machine_offline_ends_named_when_it_never_attached() -> None:
    bus = await Bus().start()

    outcome = await _outcome(bus, uuid4(), datetime.now(UTC), 1)

    assert (outcome.status, outcome.error) == ("failed", "own-machine-offline")


async def test_own_machine_offline_ends_named_when_it_stays_attached_and_silent() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()

    waiting = await _outcome(bus, cid, started, LIMIT_S - 1)
    ended = await _outcome(bus, cid, started, LIMIT_S + 1)

    assert waiting.status == "pending"
    assert (ended.status, ended.error) == ("failed", "own-machine-timeout")


async def test_own_machine_offline_ends_named_never_answered_by_another_machine() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()
    await _answer(bus, cid, provider="edge-2")
    await bus.session(T1, MACHINE, "DETACHED")

    outcome = await _outcome(bus, cid, started, 3)

    assert (outcome.status, outcome.error) == ("failed", "own-machine-offline")
    assert outcome.machine is None


async def test_own_machine_offline_ends_named_never_answered_by_another_users_machine() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()
    await bus.session(T2, MACHINE)  # another user's machine with the same name
    await _answer(bus, cid, tenant_id=T2)
    await bus.session(T1, MACHINE, "DETACHED")

    outcome = await _outcome(bus, cid, started, 3)

    assert (outcome.status, outcome.error) == ("failed", "own-machine-offline")


async def test_own_machine_offline_ends_named_never_answered_silently_by_a_cloud_model() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()
    await _answer(
        bus, cid, route="cloud", provider="cloud-provider", model_used="cloud-m"
    )
    await bus.session(T1, MACHINE, "DETACHED")

    outcome = await _outcome(bus, cid, started, 3)

    assert (outcome.status, outcome.error) == ("failed", "own-machine-offline")
    assert outcome.model is None


async def test_own_machine_offline_ends_named_when_the_machine_answers_with_a_failure() -> (
    None
):
    bus = await attached_bus()
    started = datetime.now(UTC)
    cid = uuid4()
    await _respond(bus, cid, T1, error_message="out of memory")

    outcome = await _outcome(bus, cid, started, 2)

    assert (outcome.status, outcome.error) == ("failed", "own-machine-failed")
    assert outcome.machine == MACHINE
