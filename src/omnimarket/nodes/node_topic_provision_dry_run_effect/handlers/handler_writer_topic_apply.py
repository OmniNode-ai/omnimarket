# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerWriterTopicApply: create each planned topic the broker does not hold, then apply each declared retention.bytes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from aiokafka.admin.config_resource import ConfigResource, ConfigResourceType
from confluent_kafka.admin._config import ConfigSource
from omnibase_infra.tools.contract_topic_extractor import ContractTopicExtractor

from omnimarket.models.topic_provision.model_topic_retention import (
    ModelTopicRetention,
)
from omnimarket.models.topic_provision.model_writer_topic_apply_result import (
    ModelWriterTopicApplyResult,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.adapters.broker_topics import (
    ProtocolBrokerTopicAdmin,
    ProtocolBrokerTopicCreator,
    ProtocolBrokerTopicLister,
    admin_client,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.handlers.handler_topic_provision_dry_run import (
    HandlerTopicProvisionDryRun,
)
from omnimarket.nodes.node_topic_provision_dry_run_effect.models.model_topic_provision_dry_run_request import (
    ModelTopicProvisionDryRunRequest,
)

WRITER_TOPIC_PARTITIONS = 1
WRITER_TOPIC_REPLICAS = 1
RETENTION_BYTES = "retention.bytes"
UNLIMITED = -1
PACKAGE_NODES = Path(__file__).resolve().parents[2]


class TopicRetentionApplyError(RuntimeError):
    """A declared retention could not be applied safely; the message names each topic."""


def _rank(value: int) -> float:
    """Order retention sizes with unlimited above every size."""
    return float("inf") if value == UNLIMITED else value


class HandlerWriterTopicApply:
    """Plans with the dry run, creates the planned writer topics that are absent, then applies retention.

    A topic the plan names under ``service_writer_topics`` and the broker does not list is created
    with one partition and one replica. A topic the broker already holds, or that appears between
    the list and the create, is accepted, so a second run issues no create call.

    Topic creation carries a contract's ``topic_config``; a topic created before the declaration
    keeps its old limit. So each declared retention.bytes is then applied to the topic the broker
    already holds. The limit is only ever raised, because a smaller one deletes records. The
    AlterConfigs request replaces every override of a topic, so the overrides the broker holds are
    read first and sent back with the new limit.
    """

    def __init__(
        self, lister: ProtocolBrokerTopicLister, creator: ProtocolBrokerTopicCreator
    ) -> None:
        self._lister = lister
        self._creator = creator

    async def handle(
        self, request: ModelTopicProvisionDryRunRequest
    ) -> ModelWriterTopicApplyResult:
        plan = await HandlerTopicProvisionDryRun(self._lister).handle(request)
        live = set(await self._lister.list_topics())
        created: list[str] = []
        existing: list[str] = []
        for topic in (
            *plan.service_writer_topics,
            *plan.host_unit_publish_topics,
            *plan.externally_consumed_publish_topics,
        ):
            if topic in live:
                existing.append(topic)
            elif await self._creator.create_topic(
                topic, WRITER_TOPIC_PARTITIONS, WRITER_TOPIC_REPLICAS
            ):
                created.append(topic)
            else:
                existing.append(topic)
        retention = await self._apply_retention(request.overlay.contract_roots, live)
        return ModelWriterTopicApplyResult(
            planned=plan.service_writer_topics,
            host_unit_planned=plan.host_unit_publish_topics,
            externally_consumed_planned=plan.externally_consumed_publish_topics,
            created=tuple(created),
            existing=tuple(existing),
            num_partitions=WRITER_TOPIC_PARTITIONS,
            replication_factor=WRITER_TOPIC_REPLICAS,
            retention=retention,
        )

    async def _apply_retention(
        self, contract_roots: tuple[str, ...], live: set[str]
    ) -> tuple[ModelTopicRetention, ...]:
        """Apply the declarations of this package's contracts and the overlay's roots."""
        if not isinstance(self._creator, ProtocolBrokerTopicAdmin):
            return ()
        declared: dict[str, int] = {}
        for root in (PACKAGE_NODES, *map(Path, contract_roots)):
            for entry in ContractTopicExtractor().extract(root):
                value = (entry.kafka_config or {}).get(RETENTION_BYTES)
                if value is not None:
                    declared[entry.topic] = max(
                        int(value), declared.get(entry.topic, int(value)), key=_rank
                    )
        targets = sorted(live.intersection(declared))
        rows: list[ModelTopicRetention] = []
        refusals: list[str] = []
        if targets:
            async with admin_client(self._creator.bootstrap_servers) as admin:
                for topic in targets:
                    try:
                        rows.append(await self._raise_to(admin, topic, declared[topic]))
                    except TopicRetentionApplyError as exc:
                        refusals.append(f"{topic}: {exc}")
        if refusals:
            raise TopicRetentionApplyError("; ".join(refusals))
        return tuple(rows)

    async def _raise_to(
        self, admin: Any, topic: str, wanted: int
    ) -> ModelTopicRetention:
        """Read one topic's limit and raise it when the declaration is larger."""
        [response] = await admin.describe_configs(
            [ConfigResource(ConfigResourceType.TOPIC, topic)]
        )
        error_code, message, _, _, entries = response.resources[0]
        if error_code != 0:
            raise TopicRetentionApplyError(
                f"describe refused (error {error_code}: {message})"
            )
        held = int(next(e[1] for e in entries if e[0] == RETENTION_BYTES))
        action = "unchanged" if held == wanted else "kept_larger"
        if _rank(wanted) > _rank(held):
            action = "raised"
            # Version 0 marks every non-default value alike, so a topic's own
            # overrides cannot be told from the broker's static settings.
            if response.API_VERSION < 1:
                raise TopicRetentionApplyError(
                    "the broker answers without config sources"
                )
            own = ConfigSource.DYNAMIC_TOPIC_CONFIG.value
            overrides = {e[0]: e[1] for e in entries if e[3] == own}
            if None in overrides.values():
                raise TopicRetentionApplyError(
                    "a hidden override value could not be sent back"
                )
            overrides[RETENTION_BYTES] = str(wanted)
            [altered] = await admin.alter_configs(
                [ConfigResource(ConfigResourceType.TOPIC, topic, configs=overrides)]
            )
            error_code, message = altered.resources[0][:2]
            if error_code != 0:
                raise TopicRetentionApplyError(
                    f"alter refused (error {error_code}: {message})"
                )
        return ModelTopicRetention(
            topic=topic, declared_bytes=wanted, broker_bytes=held, action=action
        )
