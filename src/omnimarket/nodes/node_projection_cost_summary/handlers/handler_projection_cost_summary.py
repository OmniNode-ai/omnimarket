"""Handler for repeatable cost summary projection snapshots."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from omnimarket.nodes.contract_topics import (
    contract_publish_topics,
    contract_subscribe_topics,
)
from omnimarket.nodes.node_projection_cost_summary.models import (
    ModelCostSummaryProjectionEvent,
    ModelCostSummarySnapshot,
)

_CONTRACT_PATH = Path(__file__).parent.parent / "contract.yaml"
SUBSCRIBE_TOPICS = contract_subscribe_topics(_CONTRACT_PATH)
PUBLISH_TOPICS = contract_publish_topics(_CONTRACT_PATH)
SUBSCRIBE_TOPIC_LLM_CALL_COMPLETED = SUBSCRIBE_TOPICS[0]
SUBSCRIBE_TOPIC_SAVINGS_ESTIMATED = SUBSCRIBE_TOPICS[1]
PUBLISH_TOPIC_COST_SUMMARY = PUBLISH_TOPICS[0]


class HandlerProjectionCostSummary:
    """Build a deterministic single-event cost summary snapshot.

    Writes no database table: the snapshot is returned and published.
    """

    def handle(
        self, request: ModelCostSummaryProjectionEvent
    ) -> ModelCostSummarySnapshot:
        """Return a summary snapshot for downstream dashboard consumers."""

        return ModelCostSummarySnapshot(
            window=request.window.strip(),
            snapshot_timestamp_minute=_timestamp_minute(request.timestamp),
            total_estimated_cost_usd=str(request.estimated_cost_usd),
            total_savings_usd=str(request.savings_usd),
        )


class NodeProjectionCostSummary(HandlerProjectionCostSummary):
    """ONEX entry-point wrapper for HandlerProjectionCostSummary."""


def _timestamp_minute(raw: datetime | str | None) -> str | None:
    """Return the event's own minute in UTC, or ``None`` when it carries no time."""
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return None
    if raw.tzinfo is None or raw.utcoffset() is None:
        raw = raw.replace(tzinfo=UTC)
    return raw.astimezone(UTC).replace(second=0, microsecond=0).isoformat()


__all__ = [
    "PUBLISH_TOPIC_COST_SUMMARY",
    "SUBSCRIBE_TOPIC_LLM_CALL_COMPLETED",
    "SUBSCRIBE_TOPIC_SAVINGS_ESTIMATED",
    "HandlerProjectionCostSummary",
    "NodeProjectionCostSummary",
]
