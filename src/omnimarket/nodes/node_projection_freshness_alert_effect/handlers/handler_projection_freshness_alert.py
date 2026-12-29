# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Heartbeat-carried freshness evaluation, canonical typed def-B (OMN-19513)."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_process_overlay_store,
)
from omnimarket.inference.secret_store_resolver import resolve_api_key_loop_safe
from omnimarket.nodes.contract_topics import (
    contract_publish_topics,
    contract_secret_ref,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.broker_demand_reader import (
    read_broker_demand,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.build_slack_command import (
    build_coverage_slack_command,
    build_slack_command,
    build_table_slack_command,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.classify_done_items_coverage import (
    classify_done_items_coverage,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.classify_freshness import (
    classify_freshness,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.classify_table_silence import (
    classify_table_silence,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.freshness_reader import (
    PostgresFreshnessReader,
    resolve_reads_source_dsn,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.load_declared_tables import (
    load_declared_tables,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.load_freshness_config import (
    load_coverage_checks,
    load_freshness_config,
    load_table_silence_config,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.protocol_freshness_reader import (
    ProtocolFreshnessReader,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    EnumFreshnessState,
    FreshnessPolicyError,
    ModelCoverageCheck,
    ModelCoverageObservation,
    ModelCoverageVerdict,
    ModelFreshnessCheck,
    ModelFreshnessDelivery,
    ModelFreshnessEvaluation,
    ModelFreshnessObservation,
    ModelFreshnessTrigger,
    ModelFreshnessVerdict,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelBrokerDemand,
    ModelDeclaredTable,
    ModelTableGrading,
    ModelTableSilenceSettings,
    ModelTableSilenceVerdict,
)

logger = logging.getLogger(__name__)
_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"
_CHANNEL_SECRET = "SLACK_CHANNEL_ID"


def resolve_settings_store() -> ProtocolOverlayStore | None:
    """The settings store this process declares, else its lane's snapshot."""
    return resolve_process_overlay_store()[0]


def _unknown(table: ModelDeclaredTable, error: str) -> ModelTableSilenceVerdict:
    return ModelTableSilenceVerdict(
        relation=table.relation,
        writers=tuple(writer.node for writer in table.writers),
        state=EnumFreshnessState.UNKNOWN,
        error=error,
    )


class HandlerProjectionFreshnessAlert:
    """Self-assemble the policy and read targets, then publish stale findings."""

    def __init__(
        self,
        *,
        event_publisher: Callable[[str, bytes], None] | None = None,
        reader: ProtocolFreshnessReader | None = None,
        clock: Callable[[], float] | None = None,
        contract_path: Path | None = None,
        store_resolver: Callable[
            [], ProtocolOverlayStore | None
        ] = resolve_settings_store,
        broker_reader: Callable[..., ModelBrokerDemand] = read_broker_demand,
        nodes_dir: Path | None = None,
    ) -> None:
        self._contract_path = contract_path or _CONTRACT_PATH
        self._policy, self._source, self._checks = load_freshness_config(
            self._contract_path
        )
        self._coverage_checks = load_coverage_checks(self._contract_path)
        self._store_resolver = store_resolver
        self._broker_reader = broker_reader
        self._nodes_dir = nodes_dir or _CONTRACT_PATH.parents[1]
        topics = [
            topic
            for topic in contract_publish_topics(self._contract_path)
            if "slack-publish" in topic
        ]
        if len(topics) != 1:
            raise FreshnessPolicyError("contract must declare one slack-publish topic")
        self._slack_topic = topics[0]
        self._publisher = event_publisher
        self._reader = reader
        self._clock = clock or time.time
        self._last_bucket: int | None = None

    def handle(self, request: ModelFreshnessTrigger) -> ModelFreshnessEvaluation:
        """Return every finding and delivery attempt; throttle already-read buckets."""
        epoch = self._clock()
        interval = self._policy.check_interval_seconds
        bucket = int(epoch) // interval
        if self._last_bucket is not None and bucket <= self._last_bucket:
            return ModelFreshnessEvaluation(
                evaluated=False,
                check_interval_seconds=interval,
                verdicts=(),
                deliveries=(),
            )
        self._last_bucket = bucket
        now = datetime.fromtimestamp(epoch, tz=UTC)
        correlation_id = request.correlation_id or uuid4()
        verdicts: list[ModelFreshnessVerdict] = []
        deliveries: list[ModelFreshnessDelivery] = []
        for check in self._checks:
            error: str | None = None
            observation: ModelFreshnessObservation | None = None
            try:
                if self._reader is None:
                    # Resolve at the first evaluation, so an absent DSN becomes
                    # a terminal UNKNOWN finding rather than a wiring failure.
                    self._reader = PostgresFreshnessReader(
                        dsn=resolve_reads_source_dsn(self._source),
                        now=lambda: datetime.fromtimestamp(self._clock(), tz=UTC),
                    )
                observation = ModelFreshnessObservation.model_validate(
                    self._reader.read(check)
                )
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            verdict = classify_freshness(
                check_id=check.check_id,
                now=now,
                supply_newest_at=(
                    observation.supply_newest_at if observation is not None else None
                ),
                demand_distinct_active=(
                    observation.demand_distinct_active
                    if observation is not None
                    else None
                ),
                max_age_seconds=check.max_age_seconds,
                min_distinct=check.demand.min_distinct,
                error=error,
            )
            verdicts.append(verdict)
            if verdict.state is EnumFreshnessState.UNKNOWN:
                logger.error(
                    "Freshness UNKNOWN: check_id=%s error=%s",
                    check.check_id,
                    verdict.error,
                )
            elif verdict.state is EnumFreshnessState.STALE:
                deliveries.append(self._publish(check, verdict, epoch, correlation_id))
        coverage_verdicts: list[ModelCoverageVerdict] = []
        for coverage_check in self._coverage_checks:
            error = None
            coverage = None
            try:
                if self._reader is None:
                    self._reader = PostgresFreshnessReader(
                        dsn=resolve_reads_source_dsn(self._source),
                        now=lambda: datetime.fromtimestamp(self._clock(), tz=UTC),
                    )
                coverage = ModelCoverageObservation.model_validate(
                    self._reader.read_coverage(coverage_check)
                )
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
            coverage_verdict = classify_done_items_coverage(
                check_id=coverage_check.check_id,
                demand_done_tickets=coverage.demand_done_tickets
                if coverage is not None
                else None,
                unprojected_tickets=coverage.unprojected_tickets
                if coverage is not None
                else None,
                refused_rows=(coverage.refused_rows if coverage is not None else None),
                error=error,
            )
            coverage_verdicts.append(coverage_verdict)
            if coverage_verdict.state is EnumFreshnessState.UNKNOWN:
                logger.error(
                    "Done-items coverage UNKNOWN: check_id=%s error=%s",
                    coverage_check.check_id,
                    coverage_verdict.error,
                )
            elif coverage_verdict.state is EnumFreshnessState.STALE:
                deliveries.append(
                    self._publish_coverage(
                        coverage_check, coverage_verdict, epoch, correlation_id
                    )
                )
        table_verdicts = self._grade_tables(now)
        for table_verdict in table_verdicts.verdicts:
            if table_verdict.state is EnumFreshnessState.STALE:
                assert table_verdicts.settings is not None
                deliveries.append(
                    self._publish_table(
                        table_verdict,
                        table_verdicts.settings,
                        epoch,
                        correlation_id,
                    )
                )
        return ModelFreshnessEvaluation(
            evaluated=True,
            check_interval_seconds=interval,
            verdicts=tuple(verdicts),
            deliveries=tuple(deliveries),
            coverage_verdicts=tuple(coverage_verdicts),
            table_verdicts=table_verdicts.verdicts,
        )

    def _grade_tables(self, now: datetime) -> ModelTableGrading:
        """Grade every declared table; whatever cannot be read is UNKNOWN."""
        tables: tuple[ModelDeclaredTable, ...] = ()
        try:
            config = load_table_silence_config(self._contract_path)
            if config is None:
                return ModelTableGrading(verdicts=(), settings=None)
            tables = load_declared_tables(
                self._nodes_dir, writer_group_name=config.writer_group_name
            )
            store = self._store_resolver()
            if store is None:
                raise FreshnessPolicyError("the process declares no settings store")
            settings = load_store_setting(
                config.settings_overlay_id, ModelTableSilenceSettings, store=store
            )
            interval = self._policy.check_interval_seconds
            if settings.max_silence_seconds <= interval:
                raise FreshnessPolicyError(
                    "max_silence_seconds must exceed the check interval"
                )
            readable = [t for t in tables if t.declaration_error is None]
            demand = self._broker_reader(
                topics=frozenset(
                    topic
                    for t in readable
                    for writer in t.writers
                    for topic in writer.owing_topics
                ),
                consumer_names=frozenset(
                    name
                    for t in readable
                    for writer in t.writers
                    for name in writer.consumer_names
                ),
                since=now - timedelta(seconds=settings.max_silence_seconds),
                # A record younger than one interval is not yet owed a row.
                until=now - timedelta(seconds=interval),
                timeout_seconds=settings.read_timeout_seconds,
            )
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            logger.error(
                "Declared tables UNKNOWN: count=%d error=%s", len(tables), error
            )
            if not tables:
                # The catalogue itself was unread: say so, never an empty pass.
                return ModelTableGrading(
                    verdicts=(
                        ModelTableSilenceVerdict(
                            relation="declared_tables",
                            writers=(),
                            state=EnumFreshnessState.UNKNOWN,
                            error=error,
                        ),
                    ),
                    settings=None,
                )
            return ModelTableGrading(
                verdicts=tuple(_unknown(t, error) for t in tables),
                settings=None,
            )
        verdicts: list[ModelTableSilenceVerdict] = []
        for table in tables:
            try:
                if table.declaration_error is not None:
                    raise FreshnessPolicyError(table.declaration_error)
                if table.database_ref != config.database_ref:
                    raise FreshnessPolicyError(
                        f"declared in {table.database_ref}, which this check does not read"
                    )
                if self._reader is None:
                    self._reader = PostgresFreshnessReader(
                        dsn=resolve_reads_source_dsn(self._source),
                        now=lambda: datetime.fromtimestamp(self._clock(), tz=UTC),
                    )
                verdicts.append(
                    classify_table_silence(
                        table=table,
                        now=now,
                        max_silence_seconds=settings.max_silence_seconds,
                        last_write_at=self._reader.read_last_write(
                            schema_name=table.schema_name,
                            table_name=table.table_name,
                            written_at_column=table.written_at_column,
                            timeout_seconds=settings.read_timeout_seconds,
                        ),
                        demand=demand,
                    )
                )
            except Exception as exc:
                verdicts.append(_unknown(table, f"{type(exc).__name__}: {exc}"))
        unknown = [v for v in verdicts if v.state is EnumFreshnessState.UNKNOWN]
        if unknown:
            logger.error(
                "Declared tables UNKNOWN: count=%d first_error=%s",
                len(unknown),
                unknown[0].error,
            )
        return ModelTableGrading(verdicts=tuple(verdicts), settings=settings)

    def _publish_table(
        self,
        verdict: ModelTableSilenceVerdict,
        settings: ModelTableSilenceSettings,
        epoch: float,
        correlation_id: UUID,
    ) -> ModelFreshnessDelivery:
        check_id = f"table:{verdict.relation}"
        bucket = int(epoch) // self._policy.renotify_after_seconds
        key = f"projection-freshness|{check_id}|STALE|{bucket}"
        error: str | None = None
        publisher = self._publisher
        if publisher is None:
            error = "no event_publisher was injected; Slack command was not published"
        else:
            try:
                ref = contract_secret_ref(self._contract_path, _CHANNEL_SECRET)
                secret = resolve_api_key_loop_safe(ref, env_var_fallback=ref)
                if secret is None:
                    raise RuntimeError(f"secret ref {ref!r} resolved to None")
                command = build_table_slack_command(
                    verdict=verdict,
                    max_silence_seconds=settings.max_silence_seconds,
                    channel=secret.get_secret_value(),
                    idempotency_key=key,
                    correlation_id=correlation_id,
                )
                publisher(self._slack_topic, command.model_dump_json().encode("utf-8"))
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
        if error is not None:
            logger.error(
                "Silent table alert NOT published: check_id=%s error=%s",
                check_id,
                error,
            )
        return ModelFreshnessDelivery(
            check_id=check_id,
            command_topic=self._slack_topic,
            idempotency_key=key,
            published=error is None,
            error=error,
        )

    def _publish(
        self,
        check: ModelFreshnessCheck,
        verdict: ModelFreshnessVerdict,
        epoch: float,
        correlation_id: UUID,
    ) -> ModelFreshnessDelivery:
        bucket = int(epoch) // self._policy.renotify_after_seconds
        key = f"projection-freshness|{check.check_id}|STALE|{bucket}"
        error: str | None = None
        publisher = self._publisher
        if publisher is None:
            error = "no event_publisher was injected; Slack command was not published"
        else:
            try:
                ref = contract_secret_ref(self._contract_path, _CHANNEL_SECRET)
                secret = resolve_api_key_loop_safe(ref, env_var_fallback=ref)
                if secret is None:
                    raise RuntimeError(f"secret ref {ref!r} resolved to None")
                command = build_slack_command(
                    check=check,
                    verdict=verdict,
                    channel=secret.get_secret_value(),
                    idempotency_key=key,
                    correlation_id=correlation_id,
                )
                publisher(self._slack_topic, command.model_dump_json().encode("utf-8"))
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
        if error is not None:
            logger.error(
                "Freshness alert NOT published: check_id=%s error=%s",
                check.check_id,
                error,
            )
        return ModelFreshnessDelivery(
            check_id=check.check_id,
            command_topic=self._slack_topic,
            idempotency_key=key,
            published=error is None,
            error=error,
        )

    def _publish_coverage(
        self,
        check: ModelCoverageCheck,
        verdict: ModelCoverageVerdict,
        epoch: float,
        correlation_id: UUID,
    ) -> ModelFreshnessDelivery:
        bucket = int(epoch) // self._policy.renotify_after_seconds
        key = f"projection-freshness|{check.check_id}|STALE|{bucket}"
        error: str | None = None
        publisher = self._publisher
        if publisher is None:
            error = "no event_publisher was injected; Slack command was not published"
        else:
            try:
                ref = contract_secret_ref(self._contract_path, _CHANNEL_SECRET)
                secret = resolve_api_key_loop_safe(ref, env_var_fallback=ref)
                if secret is None:
                    raise RuntimeError(f"secret ref {ref!r} resolved to None")
                command = build_coverage_slack_command(
                    check=check,
                    verdict=verdict,
                    channel=secret.get_secret_value(),
                    idempotency_key=key,
                    correlation_id=correlation_id,
                )
                publisher(self._slack_topic, command.model_dump_json().encode("utf-8"))
            except Exception as exc:
                error = f"{type(exc).__name__}: {exc}"
        if error is not None:
            logger.error(
                "Done-items coverage alert NOT published: check_id=%s error=%s",
                check.check_id,
                error,
            )
        return ModelFreshnessDelivery(
            check_id=check.check_id,
            command_topic=self._slack_topic,
            idempotency_key=key,
            published=error is None,
            error=error,
        )
