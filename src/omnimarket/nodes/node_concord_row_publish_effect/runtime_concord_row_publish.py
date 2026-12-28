# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_concord_row_publish_effect``: one pass over the store the settings name.

Exit 0 when every unseen row was published; 1 when the store cannot be read, the bus refused, or a row was too
large; 65 when the settings cannot be read.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from importlib import resources
from pathlib import Path
from typing import Any, Protocol, cast
from uuid import uuid4

import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
)
from omnimarket.nodes.node_concord_row_publish_effect.adapters.adapter_concord_store import (
    ConcordStoreReader,
)
from omnimarket.nodes.node_concord_row_publish_effect.adapters.adapter_read_position import (
    ReadPositionStore,
)
from omnimarket.nodes.node_concord_row_publish_effect.handlers.handler_concord_row_publish import (
    HandlerConcordRowPublish,
    InMemoryRowPublisher,
    ProtocolRowPublisher,
)
from omnimarket.nodes.node_concord_row_publish_effect.models.model_concord_row_publish import (
    ModelConcordRowEvent,
    ModelConcordRowPublishRequest,
    ModelConcordRowPublishResult,
    ModelConcordRowPublishSettings,
)

NODE = "node_concord_row_publish_effect"
EXIT_NOT_PUBLISHED = 1
EXIT_UNREADABLE = 65


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


def topic_from_contract() -> str:
    """The one topic the node's contract declares."""
    (topic,) = _contract()["event_bus"]["publish_topics"]
    return str(topic)


async def load_settings(
    settings_file: Path | None,
    settings_store: ProtocolOverlayStore | None,
) -> ModelConcordRowPublishSettings:
    """The contract's defaults, then the settings store's record of this node, then the file ``--settings`` names."""
    values: dict[str, Any] = dict(_contract()["settings_defaults"])
    store = settings_store or declared_store_from_inputs(NODE, bootstrap_overlay=True)
    if store is not None:
        record = await store.read_current(NODE)
        if record is not None:
            values.update(cast("Mapping[str, Any]", record["document"]))
    if settings_file is not None:
        values.update(yaml.safe_load(settings_file.read_text(encoding="utf-8")))
    return ModelConcordRowPublishSettings.model_validate(values)


class ProtocolEnvelopeBus(Protocol):
    async def publish(self, topic: str, key: bytes, value: bytes) -> None: ...


class BusRowPublisher:
    """One envelope per row on an open bus, keyed by the event id."""

    def __init__(self, bus: ProtocolEnvelopeBus, topic: str) -> None:
        self._bus = bus
        self._topic = topic

    async def publish(self, event: ModelConcordRowEvent) -> None:
        envelope = ModelEventEnvelope[ModelConcordRowEvent](
            envelope_id=event.event_id,
            correlation_id=uuid4(),
            event_type=self._topic,
            payload=event,
        )
        await self._bus.publish(
            self._topic,
            str(event.event_id).encode("utf-8"),
            envelope.model_dump_json().encode("utf-8"),
        )


@asynccontextmanager
async def _publisher(
    settings: ModelConcordRowPublishSettings,
) -> AsyncIterator[ProtocolRowPublisher]:
    if settings.bus == "inmemory":
        yield InMemoryRowPublisher()
        return
    bootstrap = settings.kafka_bootstrap
    async with open_lane_bus(
        bus="kafka",
        lane=None if bootstrap else settings.bus_lane,
        kafka_bootstrap=bootstrap,
        root=Path(settings.workspace_root) if settings.workspace_root else None,
    ) as bus:
        yield BusRowPublisher(bus, topic_from_contract())


async def run(
    settings: ModelConcordRowPublishSettings,
) -> ModelConcordRowPublishResult:
    async with _publisher(settings) as publisher:
        handler = HandlerConcordRowPublish(
            reader=ConcordStoreReader(Path(settings.store_path)),
            position=ReadPositionStore(Path(settings.position_path)),
            publisher=publisher,
        )
        return await handler.handle(
            ModelConcordRowPublishRequest(store_id=settings.store_id)
        )


def main(
    argv: list[str] | None = None,
    *,
    settings_store: ProtocolOverlayStore | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog=NODE, description=__doc__)
    parser.add_argument(
        "--settings",
        type=Path,
        help="a YAML mapping of settings that overrides the store",
    )
    args = parser.parse_args(argv)
    try:
        settings = asyncio.run(load_settings(args.settings, settings_store))
    except Exception as exc:  # no store location, or a store that did not answer
        sys.stderr.write(f"{NODE}: the settings cannot be read: {exc}\n")
        return EXIT_UNREADABLE
    try:
        result = asyncio.run(run(settings))
    except (
        Exception
    ) as exc:  # the store or the bus did not answer; the next pass reads again
        sys.stderr.write(f"{NODE}: {type(exc).__name__}: {exc}\n")
        return EXIT_NOT_PUBLISHED
    sys.stdout.write(result.model_dump_json() + "\n")
    return EXIT_NOT_PUBLISHED if result.refused else 0


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["BusRowPublisher", "main", "run", "topic_from_contract"]
