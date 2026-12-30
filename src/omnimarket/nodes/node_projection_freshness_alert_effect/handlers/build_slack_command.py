# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render a stale finding as one plain mrkdwn message."""

from uuid import UUID

from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    ModelCoverageCheck,
    ModelCoverageVerdict,
    ModelFreshnessCheck,
    ModelFreshnessSlackCommand,
    ModelFreshnessVerdict,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelTableSilenceVerdict,
)

# Unit conversion, not an alert threshold.
_SECONDS_PER_MINUTE = 60


def build_slack_command(
    *,
    check: ModelFreshnessCheck,
    verdict: ModelFreshnessVerdict,
    channel: str,
    idempotency_key: str,
    correlation_id: UUID,
) -> ModelFreshnessSlackCommand:
    """All alert facts and correlation context travel on the existing Slack command."""
    newest = (
        verdict.supply_newest_at.isoformat()
        if verdict.supply_newest_at is not None
        else "none"
    )
    age = (
        f"{verdict.age_seconds / _SECONDS_PER_MINUTE:.1f}"
        if verdict.age_seconds is not None
        else "unknown"
    )
    text = (
        f":rotating_light: *STALE PROJECTION* — `{check.supply.relation}` newest row {newest} "
        f"({age} min old, limit {check.max_age_seconds / _SECONDS_PER_MINUTE:g} min) "
        f"while {verdict.demand_distinct_active} distinct `{check.demand.distinct_column}` "
        f"wrote `{check.demand.relation}` in the last {check.demand.window_seconds / _SECONDS_PER_MINUTE:g} min\n"
        f"correlation_id={correlation_id}"
    )
    return ModelFreshnessSlackCommand(
        channel=channel,
        text=text,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )


def build_coverage_slack_command(
    *,
    check: ModelCoverageCheck,
    verdict: ModelCoverageVerdict,
    channel: str,
    idempotency_key: str,
    correlation_id: UUID,
) -> ModelFreshnessSlackCommand:
    """Render unprojected done events as one plain mrkdwn message."""
    refused_clause = (
        f"; {verdict.refused_rows} ledger rows could not be parsed"
        if verdict.refused_rows is not None and verdict.refused_rows > 0
        else ""
    )
    text = (
        f":rotating_light: *UNPROJECTED DONE ITEMS* — {verdict.unprojected_tickets} of {verdict.demand_done_tickets} tickets with a done event in `{check.demand_relation}` older than {check.max_age_seconds / _SECONDS_PER_MINUTE:g} min have no matching row in `{check.supply_relation}` (lookback {check.lookback_seconds / _SECONDS_PER_MINUTE:g} min){refused_clause}\n"
        f"correlation_id={correlation_id}"
    )
    return ModelFreshnessSlackCommand(
        channel=channel,
        text=text,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )


def build_table_slack_command(
    *,
    verdict: ModelTableSilenceVerdict,
    max_silence_seconds: int,
    channel: str,
    idempotency_key: str,
    correlation_id: UUID,
) -> ModelFreshnessSlackCommand:
    """Name the table, its writer and the last write time in one message."""
    last = (
        verdict.last_write_at.isoformat()
        if verdict.last_write_at is not None
        else "never"
    )
    why = (
        f"{verdict.records_received} records arrived on its subscribed topics"
        if verdict.writer_consuming
        else "the writer has no consumer on this lane"
    )
    writers = ", ".join(f"`{writer}`" for writer in verdict.writers)
    text = (
        f":rotating_light: *SILENT TABLE* — `{verdict.relation}` written by {writers}: "
        f"last write {last}, none within {max_silence_seconds / _SECONDS_PER_MINUTE:g} min; {why}\n"
        f"correlation_id={correlation_id}"
    )
    return ModelFreshnessSlackCommand(
        channel=channel,
        text=text,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )
