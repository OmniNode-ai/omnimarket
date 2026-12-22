# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A set published while a runtime is rolling is answered by the store it was sent to (OMN-26635).

The runtime attaches a contract at boot when it consumes a command topic and one of its topics holds a record.
A contract that consumes only event topics is deferred to the first new record, and that start is queued behind
every other deferred start: on the dev lane it ran for more than ten minutes after a roll, while the set
command gives up after its own reply window. The boot split, its topic measure and the set and projection
handlers here are the real ones; the broker is in memory and the deferred-start queue does not drain.
"""

from __future__ import annotations

import asyncio
import json
from importlib import resources
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from aiokafka.structs import TopicPartition
from omnibase_infra.handlers.boot_demand_split import split_boot_set_by_demand
from omnibase_infra.handlers.kafka_demand_measure import split_in_use
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.health.contract_attach_readiness_gate import (
    derive_required_contract_names,
)

from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    KEY_OWNER,
    LOADED_TOPIC,
    OVERLAY_ID,
    PROJECTION_NODE,
    SET_TOPIC,
    Loopback,
    default_load,
)

pytestmark = pytest.mark.unit


def _manifest() -> Any:
    path = resources.files(f"omnimarket.nodes.{PROJECTION_NODE}") / "contract.yaml"
    manifest = discover_contracts_from_paths([Path(str(path))])
    assert not manifest.errors, manifest.errors
    return manifest


class _RollingRuntime(Loopback):
    """The broker keeps what is published; the projection reads it only once the runtime attaches it."""

    def __init__(self) -> None:
        super().__init__()
        self.attached = False
        self.unread: list[dict[str, Any]] = []
        self.published = asyncio.Event()

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> None:
        assert topic == SET_TOPIC, topic
        payload = json.loads(value)
        if self.attached:
            await self.deliver(payload)
        else:
            self.unread.append(payload)
        self.published.set()

    async def boot(self) -> None:
        """The new runtime's boot split, after the write is already on the broker."""
        contract = _manifest().contracts[0]
        assert contract.event_bus is not None

        async def watch_idle_topics(
            topics: Any, on_first_record: Any, *, watch_retained: Any = ()
        ) -> tuple[frozenset[str], Any]:
            # The loaded topic holds records; a topic nothing has published on yet holds none.
            logical_of = {topic: topic for topic in topics}
            measured = [TopicPartition(topic, 0) for topic in logical_of]
            in_use, _watched = split_in_use(
                logical_of,
                {LOADED_TOPIC},
                set(logical_of),
                set(watch_retained),
                measured,
            )

            async def stop() -> None:
                return None

            return in_use, stop

        async def queued_behind_every_other_start(*_: Any) -> Any:
            await asyncio.Event().wait()

        boot = await split_boot_set_by_demand(
            cast("Any", [(SimpleNamespace(contract_name=contract.name), contract)]),
            watch_idle_topics=watch_idle_topics,
            start=queued_behind_every_other_start,
            exclude=lambda *_: None,
            watch_stops_out=None,
            defer_retained=True,
        )
        if boot:
            self.attached = True
            for payload in self.unread:
                await self.deliver(payload)


@pytest.mark.asyncio
async def test_overlay_set_answered_after_restart_when_published_before_attach() -> (
    None
):
    broker = _RollingRuntime()
    await broker.seed(default_load())
    command = broker.handler(reply_timeout_s=0.2, max_attempts=2)
    request = ModelOverlaySettingSetRequest(
        overlay_id=OVERLAY_ID, key=KEY_OWNER, value="owner-b", actor="ccp3-test"
    )

    setting = asyncio.create_task(command.handle(request))
    await broker.published.wait()
    await broker.boot()
    result = await setting

    assert result.revision == broker.snapshot()["revision"]
    assert broker.snapshot()["document"][KEY_OWNER] == "owner-b"


def test_overlay_set_answered_after_restart_readiness_waits_for_the_store() -> None:
    """A rolled pod is not Ready until the store's consumer is attached."""
    manifest = _manifest()
    assert manifest.contracts[0].name in derive_required_contract_names(manifest)
