# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cloud delegation tenant fold's process (OMN-27910): ``python -m`` this module in its own cloud Deployment.

One consumer group subscribes by pattern to every tenant's wire topic of the contract's canonical delegation
terminals (``tenant-<slug>.<topic>``, the topics the batch ingest door writes), folds each record with
``fold_terminal`` and publishes it on the canonical topic, where the delegation projection writer attributes the row
to the tenant the door verified. A refused record is published on the contract's refused topic with its named
reason, so it stays readable and never blocks the partition. The offset is committed only after the publish is
confirmed, so a crash re-reads and never loses; a re-read folds to the same bytes and the projection dedups by
correlation id.

A pattern subscription covers every tenant, now or later, the way the hook ledger writer does (OMN-17427): a tenant
needs no settings row here. The broker address and its login are the runtime's own Kafka settings (ModelKafkaEventBusConfig); the consumer
group and the topics are the contract's.
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import sys
from collections.abc import Awaitable, Callable
from importlib import resources
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_delegation_tenant_fold_effect.handlers.handler_delegation_tenant_fold import (
    HandlerDelegationTenantFold,
    wire_topic_pattern,
)
from omnimarket.nodes.node_delegation_tenant_fold_effect.models.model_delegation_tenant_fold import (
    ModelTenantFoldOutcome,
    ModelTenantFoldRequest,
    ModelTenantWireRecord,
)

logger = logging.getLogger(__name__)

NODE = "node_delegation_tenant_fold_effect"

Publish = Callable[
    [str, bytes | None, bytes, tuple[tuple[str, bytes], ...]], Awaitable[None]
]


class ModelFoldConfig(BaseModel):
    """The fold's declared topics and consumer group, from its contract's config block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    canonical_topics: frozenset[str] = Field(min_length=1)
    refused_topic: str = Field(min_length=1)
    consumer_group: str = Field(min_length=1)


def load_fold_config() -> ModelFoldConfig:
    """The fold's config block, read from the node package's contract by node name."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    contract: dict[str, Any] = yaml.safe_load(text)
    return ModelFoldConfig.model_validate(contract["config"])


async def fold_one(
    record: ModelTenantWireRecord,
    handler: HandlerDelegationTenantFold,
    publish: Publish,
    canonical_topics: frozenset[str],
    refused_topic: str,
    *,
    partition: int,
    offset: int,
) -> ModelTenantFoldOutcome:
    """Fold one record and publish the result: the folded record, or a named refusal on the refused topic."""
    outcome = handler.handle(
        ModelTenantFoldRequest(record=record, canonical_topics=canonical_topics)
    )
    if (
        outcome.decision == "folded"
        and outcome.topic is not None
        and outcome.value is not None
    ):
        await publish(outcome.topic, outcome.key, outcome.value, outcome.headers)
        return outcome
    logger.warning(
        "delegation tenant fold refused %s[%d]@%d: %s",
        record.wire_topic,
        partition,
        offset,
        outcome.reason,
    )
    refusal = {
        "reason": outcome.reason,
        "wire_topic": record.wire_topic,
        "partition": partition,
        "offset": offset,
        "tenant_slug": outcome.tenant_slug,
    }
    await publish(
        refused_topic,
        record.key,
        json.dumps(refusal, sort_keys=True).encode("utf-8"),
        (),
    )
    return outcome


async def run(stop: asyncio.Event) -> None:
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
    from omnibase_infra.event_bus.kafka_auth import build_aiokafka_auth_kwargs_from_env
    from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig

    config = load_fold_config()
    brokers = ModelKafkaEventBusConfig.default().bootstrap_servers
    handler = HandlerDelegationTenantFold()
    consumer = AIOKafkaConsumer(
        bootstrap_servers=brokers,
        group_id=config.consumer_group,
        enable_auto_commit=False,
        auto_offset_reset="earliest",
        metadata_max_age_ms=60_000,
        **build_aiokafka_auth_kwargs_from_env(),
    )
    producer = AIOKafkaProducer(
        bootstrap_servers=brokers, acks="all", **build_aiokafka_auth_kwargs_from_env()
    )

    async def publish(
        topic: str,
        key: bytes | None,
        value: bytes,
        headers: tuple[tuple[str, bytes], ...],
    ) -> None:
        await producer.send_and_wait(topic, value, key=key, headers=list(headers))

    await producer.start()
    await consumer.start()
    consumer.subscribe(pattern=wire_topic_pattern(config.canonical_topics))
    logger.info(
        "delegation tenant fold consuming %s as %s",
        sorted(config.canonical_topics),
        config.consumer_group,
    )
    folded = refused = 0
    try:
        while not stop.is_set():
            batches = await consumer.getmany(timeout_ms=1_000, max_records=200)
            for messages in batches.values():
                for message in messages:
                    record = ModelTenantWireRecord(
                        wire_topic=message.topic,
                        key=message.key,
                        value=message.value or b"",
                        headers=tuple(message.headers or ()),
                    )
                    outcome = await fold_one(
                        record,
                        handler,
                        publish,
                        config.canonical_topics,
                        config.refused_topic,
                        partition=message.partition,
                        offset=message.offset,
                    )
                    if outcome.decision == "folded":
                        folded += 1
                    else:
                        refused += 1
            if batches:
                await consumer.commit()
                logger.info(
                    "delegation tenant fold folded=%d refused=%d", folded, refused
                )
    finally:
        await consumer.stop()
        await producer.stop()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    stop = asyncio.Event()

    async def _main() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await run(stop)

    asyncio.run(_main())
    return 0


if __name__ == "__main__":
    sys.exit(main())
