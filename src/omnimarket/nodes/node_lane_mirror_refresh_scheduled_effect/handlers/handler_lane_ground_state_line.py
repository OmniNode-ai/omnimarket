# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one ground-state line per lab lane, and its three alarm conditions (OMN-17541).

It is an addition: it reads the latest golden receipt and a freshly computed identity and returns
its own line. It touches no other line of the report.
"""

from __future__ import annotations

from datetime import timedelta

from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh import (
    EnumReceiptState,
    ModelLaneLine,
)
from omnimarket.nodes.node_lane_mirror_refresh_scheduled_effect.models.model_lane_refresh_tick_request import (
    ModelLaneGroundStateRequest,
)

STALE_AFTER = timedelta(hours=26)
_OK = (EnumReceiptState.GATED_OK, EnumReceiptState.NO_MOVE)


class HandlerLaneGroundStateLine:
    def handle(self, request: ModelLaneGroundStateRequest) -> ModelLaneLine:
        lane_id = request.lane_id
        receipts = request.receipts
        fresh_identity_hash = request.fresh_identity_hash
        now = request.now
        latest = max(
            (r for r in receipts if r.lane_id == lane_id and r.ended_at is not None),
            key=lambda r: r.ended_at or now,
            default=None,
        )
        if latest is None or latest.ended_at is None:
            return ModelLaneLine(
                lane_id=lane_id,
                line=f"lane {lane_id}: ALERT no refresh receipt on the projection route",
                alarms=("no_receipt",),
            )
        alarms: list[str] = []
        age = now - latest.ended_at
        if age > STALE_AFTER:
            alarms.append("stale")
        if latest.state not in _OK:
            alarms.append("state")
        if latest.identity_hash != fresh_identity_hash:
            alarms.append("identity_drift")
        hours = int(age.total_seconds() // 3600)
        head = "ALERT" if alarms else "ok"
        tail = f" [{','.join(alarms)}]" if alarms else ""
        return ModelLaneLine(
            lane_id=lane_id,
            line=(
                f"lane {lane_id}: {head} {latest.state.value} {hours}h ago "
                f"identity={latest.identity_hash[:12]}{tail}"
            ),
            alarms=tuple(alarms),
        )
