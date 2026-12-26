# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The guard's alarm over the lab alarm delivery (node_lab_alarm_deliver_effect), run in process as the lab alarm runs it.

The delivery owns the channel, its credentials, the one-post-per-episode rule and the ledger row; its overlay is read only
when there is something to raise or clear, so a cool host never depends on it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import load_overlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.runtime_lab_alarm_deliver import (
    build_handler,
)

CONDITION = "host_thermal"


def _correlation(host: str) -> str:
    return f"host-thermal-guard-{host}-{datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"


def _deliver(request: ModelLabAlarmDeliveryRequest) -> str:
    result = build_handler(load_overlay()).handle(request)
    return "; ".join(d.failure for d in result.deliveries if d.failure)[:300]


class DeliveryThermalAlarm:
    """Raises and clears the ``host_thermal`` condition, one subject per host."""

    def __init__(
        self, deliver: Callable[[ModelLabAlarmDeliveryRequest], str] = _deliver
    ) -> None:
        self._deliver = deliver

    def _send(self, request: ModelLabAlarmDeliveryRequest) -> str:
        try:
            return self._deliver(request)
        except (
            Exception
        ) as exc:  # any failure of the path is one fact: the alarm did not get out
            return type(exc).__name__

    def raised(self, host: str, detail: str) -> str:
        return self._send(
            ModelLabAlarmDeliveryRequest(
                correlation_id=_correlation(host),
                condition=CONDITION,
                outcome=EnumDeliveryCondition.ALARM,
                alarms=(
                    ModelLabAlarm(condition=CONDITION, subject=host, detail=detail),
                ),
                evidence=detail,
            )
        )

    def cleared(self, host: str, detail: str) -> str:
        return self._send(
            ModelLabAlarmDeliveryRequest(
                correlation_id=_correlation(host),
                condition=CONDITION,
                outcome=EnumDeliveryCondition.OK,
                recovery_detail=detail,
                evidence=detail,
            )
        )
