# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure grading of one declared table (OMN-19513)."""

from datetime import datetime

from omnimarket.nodes.node_projection_freshness_alert_effect.models.enum_freshness_state import (
    EnumFreshnessState,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelBrokerDemand,
    ModelDeclaredTable,
    ModelTableSilenceVerdict,
)


def has_consumer(names: tuple[str, ...], live_groups: tuple[str, ...]) -> bool:
    """Whether a group with members is named for the writer."""
    return any(
        group == name or f".{name}." in f".{group}."
        for group in live_groups
        for name in names
    )


def classify_table_silence(
    *,
    table: ModelDeclaredTable,
    now: datetime,
    max_silence_seconds: int,
    last_write_at: datetime | None,
    demand: ModelBrokerDemand,
) -> ModelTableSilenceVerdict:
    """A recent row is FRESH; else no consumer, or received records, is STALE."""
    records = sum(
        demand.records_by_topic[topic]
        for topic in {t for writer in table.writers for t in writer.owing_topics}
    )
    consuming = any(
        has_consumer(writer.consumer_names, demand.live_groups)
        for writer in table.writers
    )
    recent = (
        last_write_at is not None
        and (now - last_write_at).total_seconds() <= max_silence_seconds
    )
    if recent:
        state = EnumFreshnessState.FRESH
    elif not consuming or records > 0:
        state = EnumFreshnessState.STALE
    else:
        state = EnumFreshnessState.IDLE
    return ModelTableSilenceVerdict(
        relation=table.relation,
        writers=tuple(writer.node for writer in table.writers),
        state=state,
        last_write_at=last_write_at,
        records_received=records,
        writer_consuming=consuming,
    )


__all__ = ["classify_table_silence", "has_consumer"]
