# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared fixtures of the batch pull door tests.

The bus is the runtime's own in-memory event bus and the door is built the way the runtime builds it: the domain plugin
registers the reader in a real container and the contract's dependencies are resolved from it. Only the broker is absent.
"""

from __future__ import annotations

import base64
import json
from collections.abc import MutableMapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode
from uuid import UUID, uuid4, uuid5

from omnibase_core.container import ModelONEXContainer
from omnibase_core.models.runtime.model_domain_plugin import ModelDomainPluginConfig
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models import ModelEventHeaders
from omnibase_infra.runtime.contract_dependency_resolver import (
    ContractDependencyResolver,
)

from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.node_gateway_batch_pull_effect.asgi import (
    BatchPullApp,
    create_app,
    mount_prefix,
)
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import (
    CONTRACT_PATH,
    ModelBatchPullSettings,
    contract_defaults,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    T1,
    T2,
    make_overlay,
    mint,
)

PREFIX = mount_prefix()
SETTINGS = ModelBatchPullSettings.model_validate({})
TOPIC: str = SETTINGS.topics[0]
OTHER_TOPIC: str = SETTINGS.topics[1]
SLUGS = {T1: "a", T2: "b"}


class Bus:
    """The event bus as the cloud writes to it; it outlives every door built over it."""

    def __init__(self, event_bus: Any = None) -> None:
        self.event_bus = event_bus or EventBusInmemory(environment="test", group="test")

    async def start(self) -> Bus:
        await self.event_bus.start()
        return self

    async def send(
        self,
        tenant_id: str,
        value: bytes,
        *,
        to: str | None,
        topic: str = TOPIC,
        key: bytes | None = None,
    ) -> None:
        """Publish one command on the tenant's wire topic, addressed to machine ``to``."""
        headers = ModelEventHeaders(
            source="cloud",
            event_type="command",
            timestamp=datetime.now(UTC),
            destination=to,
        )
        await self.event_bus.publish(
            f"tenant-{SLUGS[tenant_id]}.{topic}", key, value, headers
        )

    async def session(
        self,
        tenant_id: str,
        runtime_id: str,
        event_type: str = "ATTACHED",
        *,
        at: datetime | None = None,
        served_models: tuple[str, ...] | None = None,
    ) -> None:
        """Publish the session event the gateway attach node publishes for a machine."""
        emitted = at or datetime.now(UTC)
        event = {
            "event_type": event_type,
            "session_id": str(uuid5(UUID(tenant_id), runtime_id)),
            "tenant_id": tenant_id,
            "tenant_slug": SLUGS[tenant_id],
            "principal_id": "p",
            "edge_instance_id": runtime_id,
            "emitted_at": emitted.isoformat(),
        }
        if served_models is not None:
            event["served_models"] = list(served_models)
        envelope = {
            "correlation_id": str(uuid4()),
            "payload": {"session_event": event},
        }
        headers = ModelEventHeaders(
            source="gateway", event_type="gateway.session", timestamp=emitted
        )
        await self.event_bus.publish(
            SETTINGS.session_topic, None, json.dumps(envelope).encode(), headers
        )


async def attached_bus() -> Bus:
    """A bus on which tenant a holds edge-1 and edge-2, and tenant b holds edge-b."""
    bus = await Bus().start()
    await bus.session(T1, "edge-1")
    await bus.session(T1, "edge-2")
    await bus.session(T2, "edge-b")
    return bus


def plugin_config(
    container: ModelONEXContainer, event_bus: object
) -> ModelDomainPluginConfig:
    return ModelDomainPluginConfig(
        container=container,
        event_bus=event_bus,
        correlation_id=uuid4(),
        input_topic="unused",
        output_topic="unused",
        consumer_group="unused",
    )


async def door(bus: Bus, **settings: object) -> BatchPullApp:
    """A door with nothing in common with any other but the bus: new container, new reader, new app."""
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(plugin_config(container, bus.event_bus))
    dependencies = await ContractDependencyResolver(container).resolve_from_path(
        CONTRACT_PATH
    )
    app = create_app(
        dependencies,
        settings=ModelBatchPullSettings.model_validate(
            {**contract_defaults(), **settings}
        ),
        caller_rules=make_overlay(),
    )
    assert isinstance(app, BatchPullApp)
    return app


@dataclass
class Answer:
    status: int
    raw: bytes

    @property
    def body(self) -> dict[str, Any]:
        loaded: dict[str, Any] = json.loads(self.raw)
        return loaded

    @property
    def cursor(self) -> str:
        return str(self.body["next_cursor"])

    @property
    def values(self) -> list[bytes]:
        return [base64.b64decode(r["value"]) for r in self.body["records"]]


async def pull(
    app: Any,
    runtime_id: str | None = "edge-1",
    *,
    tenant_id: str = T1,
    cursor: str | None = None,
    max_records: int | None = None,
    wait: float | None = None,
    bearer: str | None = None,
    query: str | None = None,
    method: str = "GET",
    path: str = PREFIX,
) -> Answer:
    fields = {
        "runtime_id": runtime_id,
        "cursor": cursor,
        "max_records": max_records,
        "wait": wait,
    }
    given = {name: value for name, value in fields.items() if value is not None}
    credential = (
        mint(tenant_id=tenant_id, slug=SLUGS[tenant_id]) if bearer is None else bearer
    )
    headers = [(b"host", b"door")]
    if credential:
        headers.append((b"authorization", f"Bearer {credential}".encode()))
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> dict[str, Any]:
        raise AssertionError("a pull has no body to read")

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": (urlencode(given) if query is None else query).encode(),
            "headers": headers,
        },
        receive,
        send,
    )
    raw = b"".join(m.get("body", b"") for m in sent[1:])
    return Answer(sent[0]["status"], raw)
