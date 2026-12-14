# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bus tick's topic log on the overlay's declared bus lane (OMN-19998).

The broker and the client transport resolve from the lane declaration under the workspace root, as
every lane client's do, or from the client transport bound for a broker the overlay names in place of
a lane for a proof.
The read assigns the topic's partitions and seeks to the last records of each: it joins no consumer
group and commits nothing, so a pass leaves nothing on the broker and no group coordinator is asked
(the observe unit's per-host group stalled on exactly that). The append waits for every in-sync
replica's acknowledgement.
"""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    ModelTopicLogRecord,
    ModelTopicTail,
)
from omnimarket.topic_namespace import apply_topic_namespace

_POLL_TIMEOUT_MS = 2_000
_SASL_ENVIRONMENT = ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD")


class LaneTopicLog:
    """ProtocolTopicLog over the overlay's bus lane or lab broker."""

    def __init__(
        self,
        *,
        bus_lane: str | None,
        workspace_root: str | None,
        bootstrap_servers: str | None,
        timeout_seconds: float,
    ) -> None:
        self._lane = bus_lane
        self._root = workspace_root
        self._bootstrap = bootstrap_servers
        self._timeout = timeout_seconds

    def _client_options(self) -> dict[str, Any]:
        if not self._lane:
            # a broker named in place of a lane (a proof): the client transport bound for that
            # address answers, else the standard runtime Kafka environment
            from omnibase_infra.event_bus.kafka_auth import (
                build_aiokafka_auth_kwargs_for,
            )

            auth = dict(build_aiokafka_auth_kwargs_for(str(self._bootstrap)))
            auth.setdefault("security_protocol", "PLAINTEXT")
            return {"bootstrap_servers": self._bootstrap, **auth}
        # Imported here: the in-memory backend must not need a Kafka client.
        from omnibase_infra.cli.delegate_lane_credentials import resolve_lane_binding

        environ = dict(os.environ)
        if self._root:
            environ["OMNIBASE_PATH"] = str(
                Path(os.path.expanduser(os.path.expandvars(self._root)))
            )
        selection, transport = resolve_lane_binding(self._lane, environ=environ)
        source: Any = transport if transport is not None else selection
        options: dict[str, Any] = {
            "bootstrap_servers": source.bootstrap_servers,
            "security_protocol": source.security_protocol or "PLAINTEXT",
        }
        if source.sasl_mechanism is not None:
            options["sasl_mechanism"] = source.sasl_mechanism
        if transport is not None:
            username, password = transport.sasl_username, transport.sasl_password
            secret = password.get_secret_value() if password is not None else None
        else:
            # a lab host holds the lane's SASL identity in its environment, not a client store
            username, secret = (
                os.environ.get(name, "").strip() or None for name in _SASL_ENVIRONMENT
            )
        if username is not None:
            options["sasl_plain_username"] = username
        if secret is not None:
            options["sasl_plain_password"] = secret
        return options

    def tail(self, topic: str, max_records: int) -> ModelTopicTail:
        return asyncio.run(
            asyncio.wait_for(self._tail(topic, max_records), self._timeout)
        )

    def append(self, topic: str, key: str, value: bytes) -> None:
        asyncio.run(asyncio.wait_for(self._append(topic, key, value), self._timeout))

    async def _tail(self, topic: str, max_records: int) -> ModelTopicTail:
        from aiokafka import AIOKafkaConsumer

        name = apply_topic_namespace(topic)
        # a topic named at construction with no group is assigned every partition at start
        options = self._client_options()
        consumer: Any = AIOKafkaConsumer(
            name,
            group_id=None,
            enable_auto_commit=False,
            security_protocol=options.pop("security_protocol"),
            **options,
        )
        found: list[ModelTopicLogRecord] = []
        truncated: set[int] = set()
        try:
            await consumer.start()
            partitions = sorted(consumer.assignment(), key=lambda tp: tp.partition)
            if not partitions:
                return (
                    ModelTopicTail()
                )  # the topic does not exist yet: nothing was written
            ends = await consumer.end_offsets(partitions)
            begins = await consumer.beginning_offsets(partitions)
            pending = set()
            for tp in partitions:
                start = max(begins[tp], ends[tp] - max_records)
                if start > begins[tp]:
                    truncated.add(tp.partition)
                if start < ends[tp]:
                    consumer.seek(tp, start)
                    pending.add(tp)
            while pending:
                batch = await consumer.getmany(*pending, timeout_ms=_POLL_TIMEOUT_MS)
                for tp, records in batch.items():
                    for record in records:
                        if record.offset >= ends[tp] or record.value is None:
                            continue
                        found.append(
                            ModelTopicLogRecord(
                                partition=tp.partition,
                                offset=record.offset,
                                timestamp=datetime.fromtimestamp(
                                    record.timestamp / 1000, UTC
                                ),
                                key=(record.key or b"").decode("utf-8", "replace"),
                                value=bytes(record.value),
                            )
                        )
                for tp in tuple(pending):
                    if await consumer.position(tp) >= ends[tp]:
                        pending.discard(tp)
        finally:
            await consumer.stop()
        found.sort(key=lambda record: (record.partition, record.offset))
        return ModelTopicTail(records=tuple(found), truncated=frozenset(truncated))

    async def _append(self, topic: str, key: str, value: bytes) -> None:
        from aiokafka import AIOKafkaProducer

        options = self._client_options()
        producer: Any = AIOKafkaProducer(
            acks="all",
            security_protocol=options.pop("security_protocol"),
            **options,
        )
        try:
            await producer.start()
            await producer.send_and_wait(
                apply_topic_namespace(topic), value, key=key.encode("utf-8")
            )
        finally:
            await producer.stop()


__all__: list[str] = ["LaneTopicLog"]
