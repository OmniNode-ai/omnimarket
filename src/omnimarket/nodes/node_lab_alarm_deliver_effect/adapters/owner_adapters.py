# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binds the alarm owner responder to the delivery, on the node contract's conditions and bounds (OMN-28302)."""

from __future__ import annotations

from omnimarket.handlers.alarm_owner_ask import AlarmOwners
from omnimarket.nodes.node_alarm_owner_responder_compute.handlers.handler_alarm_owner_responder import (
    HandlerAlarmOwnerResponder,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    load_declared_owners,
    load_responder_owners,
)


def delivery_alarm_owners() -> AlarmOwners:
    declared = load_responder_owners()
    declared_owners = load_declared_owners()
    responder = HandlerAlarmOwnerResponder()
    return AlarmOwners(
        responder=responder,
        conditions=frozenset(declared.conditions),
        owner_required_after_hours=declared.owner_required_after_hours,
        redispatch_after_hours=declared.redispatch_after_hours,
        declared_conditions=frozenset(declared_owners.conditions),
        declared_lane=declared_owners.lane,
    )


__all__ = ["delivery_alarm_owners"]
