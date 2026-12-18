# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fold every recorded day of a tenant with the current rule when ``onex dashboard`` starts (OMN-27474).

The after-run refresh re-folds every day only when the pricing manifest version
changed. A rule change that leaves the manifest alone (the 2026-12-17 free and
local ruling) left a store's earlier days, and its all row until the next run,
folded under the earlier rule; the dashboard start folds them once.
"""

from __future__ import annotations

from datetime import UTC
from pathlib import Path

from omnimarket.nodes.node_metering_tenant_records_effect import read_tenant_records
from omnimarket.nodes.node_projection_metering_summary import (
    ModelMeteringSummaryFoldRequest,
)
from omnimarket.nodes.node_projection_metering_summary.baseline import resolve_baseline
from omnimarket.projection.sqlite_metering_summary import (
    _AFTER_NEWEST_RUN,
    InProcessMeteringRefreshPublisher,
    ModelMeteringRefreshOutcome,
    ProtocolMeteringRefreshPublisher,
    metering_refresh_lock,
    refresh_metering_summary_topic,
    resolve_metering_baseline_model,
)


def refresh_metering_whole_tenant(
    db_path: Path,
    *,
    tenant_id: str,
    publisher: ProtocolMeteringRefreshPublisher | None = None,
    baseline_model: str | None = None,
) -> ModelMeteringRefreshOutcome | None:
    """Fold every recorded day and the all row with the current rule; None when the tenant has no runs.

    OMN-27474: the after-run refresh re-folds every day only when the pricing manifest version changed, so a rule
    change that leaves the manifest alone (the 2026-12-17 free and local ruling) left a store's earlier days, and its
    all row until the next run, folded under the earlier rule. ``onex dashboard`` calls this once at start. ``as_of``
    follows the after-run refresh (one microsecond after the newest run), so a store with nothing new folds to the
    same bytes.
    """
    sink = publisher or InProcessMeteringRefreshPublisher(db_path)
    with metering_refresh_lock(db_path):
        model = baseline_model or resolve_metering_baseline_model().model
        records = read_tenant_records(tenant_id, db_path)
        if not records:
            return None
        as_of = max(r.occurred_at for r in records).astimezone(UTC) + _AFTER_NEWEST_RUN
        sink.publish(
            refresh_metering_summary_topic(),
            ModelMeteringSummaryFoldRequest(
                tenant_id=tenant_id,
                records=records,
                baseline=resolve_baseline(model),
                baseline_model=model,
                as_of=as_of,
                days=None,
            ),
        )
    return ModelMeteringRefreshOutcome(
        tenant_id=tenant_id,
        baseline_model=model,
        as_of=as_of,
        days=None,
        whole_tenant_reason="dashboard start: every day folded with the current rule",
    )


__all__ = ["refresh_metering_whole_tenant"]
