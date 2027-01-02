# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Doubles the chain scenarios of node_work_drive_queue_effect bind into its handler."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from omnibase_core.enums.enum_delegation_routing_order_rung_kind import (
    EnumDelegationRoutingOrderRungKind,
)
from omnibase_core.models.delegation.model_delegation_routing_order_answer import (
    ModelDelegationRoutingOrderAnswer,
)
from omnibase_core.models.delegation.model_delegation_routing_order_rung import (
    ModelDelegationRoutingOrderRung,
)

from omnimarket.handlers.chain_scenarios.doubles import BindingContext
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_work_drive_queue_effect.models.model_work_drive_queued import (
    ModelWorkDriveCriteria,
)

_NOW = datetime(2026, 12, 30, 21, 0, tzinfo=UTC)


def work_drive_queue(
    _ctx: BindingContext,
) -> Callable[[], HandlerFloorFillWorkQueue]:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(), now=lambda: _NOW, lease_ttl_seconds=600
    )
    return lambda: queue


def work_drive_queue_down(_ctx: BindingContext) -> Callable[[], None]:
    def refuse() -> None:
        raise RuntimeError("queue-down")

    return refuse


def work_drive_umbrellas(_ctx: BindingContext) -> Callable[[], tuple[str, ...]]:
    return lambda: ("OMN-1",)


def work_drive_criteria(
    _ctx: BindingContext,
) -> Callable[[], Callable[[str, str, str], ModelWorkDriveCriteria]]:
    found = ModelWorkDriveCriteria(labels=("AC1",), criteria=("AC1: one job is sent",))
    return lambda: lambda _pr, _ticket, _head: found


def routed(task_class: str) -> ModelDelegationRoutingOrderAnswer:
    """A routing record that gives every task class one lab rung."""
    rung = ModelDelegationRoutingOrderRung(
        position=0,
        tier="local",
        kind=EnumDelegationRoutingOrderRungKind.LADDER,
        backend_ids=("local-example",),
        harness=None,
        model_name=None,
        max_retries=0,
        attempts=1,
        refusals=(),
    )
    return ModelDelegationRoutingOrderAnswer(
        ok=True, task_class=task_class, rungs=(rung,), refusal=None, detail=""
    )


def work_drive_route(
    _ctx: BindingContext,
) -> Callable[[str], ModelDelegationRoutingOrderAnswer]:
    return routed


def work_drive_clock(_ctx: BindingContext) -> Callable[[], datetime]:
    return lambda: _NOW
