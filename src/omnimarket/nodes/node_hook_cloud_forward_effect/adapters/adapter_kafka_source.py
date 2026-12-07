# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the lab broker's hook event topic for the lab forwarder (OMN-27010 phase 2).

No consumer group: the forwarder assigns every partition itself and keeps its own offsets on disk
(``ForwardSpool``), so it needs READ on the topic and nothing on a group, and its position is written only
after the records it covers are on disk. A first read with no offsets starts at ``start_ms`` (the
forwarder's grace before now). The broker login is read from the environment variables the settings name.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from typing import Any

from omnimarket.nodes.node_hook_cloud_forward_effect.models.model_hook_cloud_forward import (
    ModelSourceRead,
    ModelSourceRecord,
)


class HookSourceError(RuntimeError):
    """The lab broker could not be read."""


class KafkaHookSource:
    """aiokafka, one connection per read, every partition assigned by hand."""

    def __init__(
        self,
        *,
        bootstrap: str,
        sasl_mechanism: str | None,
        username_env: str | None,
        password_env: str | None,
        environ: Mapping[str, str] | None = None,
        fetch_timeout_ms: int = 5_000,
    ) -> None:
        self._bootstrap = bootstrap
        self._mechanism = sasl_mechanism
        self._username_env = username_env
        self._password_env = password_env
        self._environ = os.environ if environ is None else environ
        self._fetch_timeout_ms = fetch_timeout_ms

    def _client_login(self) -> tuple[str, dict[str, Any]]:
        """The security protocol and the SASL login the settings name (PLAINTEXT when they name none)."""
        if self._username_env is None or self._password_env is None:
            return "PLAINTEXT", {}
        username = self._environ.get(self._username_env, "")
        password = self._environ.get(self._password_env, "")
        if not username or not password:
            raise HookSourceError(
                f"{self._username_env} or {self._password_env} is not set"
            )
        return "SASL_PLAINTEXT", {
            "sasl_mechanism": self._mechanism or "SCRAM-SHA-256",
            "sasl_plain_username": username,
            "sasl_plain_password": password,
        }

    def read(
        self,
        topic: str,
        positions: dict[int, int] | None,
        start_ms: int,
        max_records: int,
    ) -> ModelSourceRead:
        try:
            return asyncio.run(self._read(topic, positions, start_ms, max_records))
        except HookSourceError:
            raise
        except Exception as exc:  # aiokafka raises untyped errors across versions
            raise HookSourceError(f"{type(exc).__name__}: {exc}") from None

    async def _read(
        self,
        topic: str,
        positions: dict[int, int] | None,
        start_ms: int,
        max_records: int,
    ) -> ModelSourceRead:
        from aiokafka import AIOKafkaConsumer, TopicPartition

        protocol, login = self._client_login()
        # Named here so the start fetches the topic's metadata (a consumer with no topic knows no partitions);
        # with no group the subscription is dropped below and every partition is assigned by hand.
        consumer = AIOKafkaConsumer(
            topic,
            bootstrap_servers=self._bootstrap,
            enable_auto_commit=False,
            group_id=None,
            security_protocol=protocol,
            **login,
        )
        await consumer.start()
        try:
            partitions = consumer.partitions_for_topic(topic)
            if not partitions:
                raise HookSourceError(f"{topic} has no partitions this login can see")
            consumer.unsubscribe()
            assigned = [TopicPartition(topic, p) for p in sorted(partitions)]
            consumer.assign(assigned)
            ends = await consumer.end_offsets(assigned)
            starts = await consumer.beginning_offsets(assigned)
            start: dict[int, int] = {}
            if positions is None:
                found = await consumer.offsets_for_times(
                    dict.fromkeys(assigned, start_ms)
                )
                for tp in assigned:
                    hit = found.get(tp)
                    start[tp.partition] = hit.offset if hit is not None else ends[tp]
            else:
                for tp in assigned:
                    start[tp.partition] = max(
                        positions.get(tp.partition, ends[tp]), starts[tp]
                    )
            for tp in assigned:
                consumer.seek(tp, start[tp.partition])
            nexts = dict(start)
            records: list[ModelSourceRecord] = []
            while len(records) < max_records and any(
                nexts[tp.partition] < ends[tp] for tp in assigned
            ):
                batch = await consumer.getmany(
                    timeout_ms=self._fetch_timeout_ms,
                    max_records=min(500, max_records - len(records)),
                )
                if not batch:
                    break
                for tp, messages in batch.items():
                    for message in messages:
                        records.append(
                            ModelSourceRecord(
                                partition=tp.partition,
                                offset=message.offset,
                                timestamp_ms=message.timestamp,
                                value=message.value or b"",
                            )
                        )
                        nexts[tp.partition] = message.offset + 1
            lag = sum(max(0, ends[tp] - nexts[tp.partition]) for tp in assigned)
            return ModelSourceRead(records=tuple(records), next_offsets=nexts, lag=lag)
        finally:
            await consumer.stop()


__all__ = ["HookSourceError", "KafkaHookSource"]
