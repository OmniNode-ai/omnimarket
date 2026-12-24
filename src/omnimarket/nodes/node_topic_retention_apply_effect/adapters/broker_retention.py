# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The broker's topic retention over a ``confluent_kafka`` AdminClient.

A change is an incremental set of the named settings only: the broker's other topic settings are untouched.
An error is reported by its type or Kafka error name, never by its message.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from confluent_kafka import KafkaException
from confluent_kafka.admin import (  # type: ignore[attr-defined]
    AdminClient,
    AlterConfigOpType,
    ConfigEntry,
    ConfigResource,
)

from omnimarket.nodes.node_topic_retention_apply_effect.models.model_topic_retention import (
    ModelLiveTopicRetention,
)
from omnimarket.nodes.node_topic_retention_apply_effect.protocols import (
    TopicRetentionReadError,
    TopicRetentionWriteError,
)


def _reason(exc: Exception) -> str:
    if isinstance(exc, KafkaException) and exc.args:
        return str(exc.args[0].name())
    return type(exc).__name__


class ConfluentTopicRetentionBroker:
    def __init__(self, admin: Any, *, timeout_seconds: int) -> None:
        self._admin = admin
        self._timeout = timeout_seconds

    @classmethod
    def connect(
        cls, bus_lane: str, *, timeout_seconds: int
    ) -> ConfluentTopicRetentionBroker:
        """The declared broker and stored login of ``bus_lane``."""
        from omnibase_infra.cli.delegate_lane_credentials import resolve_lane_binding

        selection, transport = resolve_lane_binding(bus_lane)
        config: dict[str, str | int | float | bool] = {
            "bootstrap.servers": selection.bootstrap_servers,
            "security.protocol": selection.security_protocol,
        }
        if transport is not None and transport.is_sasl:
            if transport.sasl_username is None or transport.sasl_password is None:
                raise ValueError(f"the login of bus lane {bus_lane} is incomplete")
            config.update(
                {
                    "sasl.mechanism": transport.sasl_mechanism or "",
                    "sasl.username": transport.sasl_username,
                    "sasl.password": transport.sasl_password.get_secret_value(),
                }
            )
        return cls(AdminClient(config), timeout_seconds=timeout_seconds)

    def read(self, topics: Sequence[str]) -> Mapping[str, ModelLiveTopicRetention]:
        """The live settings of each named topic the broker holds; an absent topic is left out."""
        try:
            metadata = self._admin.list_topics(timeout=self._timeout)
            present = [
                name
                for name in topics
                if name in metadata.topics and metadata.topics[name].error is None
            ]
            if not present:
                return {}
            futures = self._admin.describe_configs(
                [ConfigResource(ConfigResource.Type.TOPIC, name) for name in present],
                request_timeout=self._timeout,
            )
            live: dict[str, ModelLiveTopicRetention] = {}
            for resource, future in futures.items():
                config = future.result(timeout=self._timeout)
                partitions = metadata.topics[resource.name].partitions
                live[resource.name] = ModelLiveTopicRetention(
                    retention_bytes=int(config["retention.bytes"].value),
                    retention_ms=int(config["retention.ms"].value),
                    partitions=len(partitions),
                    replicas=max(len(p.replicas) for p in partitions.values()),
                )
        except Exception as exc:
            raise TopicRetentionReadError(_reason(exc)) from None
        return live

    def alter(self, topic: str, settings: Mapping[str, int]) -> None:
        try:
            resource = ConfigResource(
                ConfigResource.Type.TOPIC,
                topic,
                incremental_configs=[
                    ConfigEntry(
                        name,
                        str(value),
                        incremental_operation=AlterConfigOpType.SET,
                    )
                    for name, value in settings.items()
                ],
            )
            futures = self._admin.incremental_alter_configs(
                [resource], request_timeout=self._timeout
            )
            for future in futures.values():
                future.result(timeout=self._timeout)
        except Exception as exc:
            raise TopicRetentionWriteError(_reason(exc)) from None


__all__ = ["ConfluentTopicRetentionBroker"]
