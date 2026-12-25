# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read consumer groups of a bus lane, read-only (OMN-18505).

uv run python -m omnimarket.nodes.node_consumer_group_reading_effect --bus-lane dev --group <name>

Prints group state, members and their partitions, lag per partition and end offsets per
topic, and with ``--delegation-hours N`` the delegation runs per hour with no terminal.
The broker login is resolved in this process from the declared lane; it is never an
argument, printed or written. Do not infer group state from runtime log lines: a log line
is not a readback.

Exit codes: 0 the reading was taken (a group that does not exist is a reading), 1 the
broker could not be read, 2 the arguments were refused.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from importlib import resources
from typing import Any, cast

import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.models.consumer_group_reading import (
    READ_ONLY_REFUSAL,
    ModelConsumerGroupReadingRequest,
)
from omnimarket.nodes.node_consumer_group_reading_effect.handlers.handler_consumer_group_reading import (
    HandlerConsumerGroupReading,
)
from omnimarket.nodes.node_consumer_group_reading_effect.protocols import (
    ProtocolBrokerResolver,
    ProtocolGroupReader,
)


def create_container(
    reader: ProtocolGroupReader | None = None,
    resolver: ProtocolBrokerResolver | None = None,
) -> ModelONEXContainer:
    """Compose the reading: the Kafka adapter and the declared lane login unless given."""
    from omnimarket.nodes.node_consumer_group_reading_effect.adapters.kafka_group_reader import (
        KafkaGroupReader,
    )
    from omnimarket.nodes.node_runtime_coverage_effect.handlers.handler_runtime_coverage import (
        resolve_broker,
    )

    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_consumer_group_reading_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    bounds = contract["group_reading"]["bounds"]
    container = ModelONEXContainer()
    # A variable, because mypy refuses a protocol class passed straight as a key.
    reader_key = cast("type[Any]", ProtocolGroupReader)
    resolver_key = cast("type[Any]", ProtocolBrokerResolver)

    async def register() -> None:
        await container.service_registry.register_instance(
            interface=reader_key,
            instance=reader
            if reader is not None
            else KafkaGroupReader(
                bounds["request_timeout_seconds"],
                bounds["scan_seconds"],
                bounds["poll_seconds"],
            ),
        )
        await container.service_registry.register_instance(
            interface=resolver_key,
            instance=resolver if resolver is not None else resolve_broker,
        )
        await container.service_registry.register_instance(
            interface=HandlerConsumerGroupReading,
            instance=HandlerConsumerGroupReading(container),
        )

    asyncio.run(register())
    return container


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="node_consumer_group_reading_effect", description=__doc__
    )
    parser.add_argument("--bus-lane", required=True)
    parser.add_argument("--group", action="append", required=True)
    parser.add_argument("--delegation-hours", type=int, default=0)
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        sys.stderr.write(f"REFUSED {' '.join(unknown)}: {READ_ONLY_REFUSAL}\n")
        return 2
    handler = create_container().get_service(HandlerConsumerGroupReading)
    reading = asyncio.run(
        handler.handle(
            ModelConsumerGroupReadingRequest(
                bus_lane=args.bus_lane,
                groups=tuple(args.group),
                delegation_hours=args.delegation_hours,
            )
        )
    )
    sys.stdout.write(reading.model_dump_json(indent=2) + "\n")
    return 0 if reading.status == "OK" else 1


__all__ = ["create_container", "main"]
