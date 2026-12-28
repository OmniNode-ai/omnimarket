# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check tenant failing condition: a check tenant whose newest runs all failed (OMN-28022).

Each check tenant the overlay lists is read its own newest page of delegation runs from the decisions exposure
the contract names under pickup_wait_reading, through the same source the queue-wait reading uses, one instance
per tenant. A run whose terminal recorded no outcome is not judged; among the judged ones, newest first, the
newest ``consecutive_failures`` must all have failed before the tenant alarms, naming the tenant, the count, the
failing step of the newest run and its time. A pass anywhere among them raises none, and a newest judged pass
ends the tenant's episode.

A tenant whose source cannot be read, or that has no judged run, is undecided and never stops the others: the
run is ALARM when any tenant alarms, else INDETERMINATE while any is undecided, else OK.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_check_tenant import (
    EnumDelegationCheckTenantOutcome,
    ModelDelegationCheckTenantCommand,
    ModelDelegationCheckTenantResult,
    ModelDelegationCheckTenantRules,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    ModelDelegationPickupRun,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationPickupUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolDelegationPickupSource,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "delegation_check_tenant_failing"

#: How far back each tenant's newest page is asked to reach.
_LOOKBACK = timedelta(days=1)


def load_rules(path: Traversable = CONTRACT) -> ModelDelegationCheckTenantRules:
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelDelegationCheckTenantRules.model_validate(
        contract["delegation_check_tenant_failing"]
    )


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def events_for(
    result: ModelDelegationCheckTenantResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    role = (
        "delegation_check_tenant_failing_run_failed"
        if result.outcome is EnumDelegationCheckTenantOutcome.INDETERMINATE
        else "delegation_check_tenant_failing_run_completed"
    )
    return [(topics[role], result.model_dump(mode="json"))]


def _judged(
    runs: tuple[ModelDelegationPickupRun, ...],
) -> tuple[ModelDelegationPickupRun, ...]:
    """The runs a terminal recorded an outcome for, newest written first."""
    return tuple(
        sorted(
            (run for run in runs if run.terminal_ok is not None),
            key=lambda run: run.written_at,
            reverse=True,
        )
    )


class HandlerDelegationCheckTenantFailing:
    """Read each check tenant's newest runs; one whose last judged ones all failed alarms."""

    def __init__(
        self,
        *,
        rules: ModelDelegationCheckTenantRules,
        sources: Mapping[str, ProtocolDelegationPickupSource],
        delivery: ProtocolAlarmDelivery | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._rules = rules
        self._sources = sources
        self._delivery = delivery
        self._clock = clock

    def handle(
        self, request: ModelDelegationCheckTenantCommand
    ) -> ModelDelegationCheckTenantResult:
        alarms: list[ModelLabAlarm] = []
        recovered: list[str] = []
        undecided: list[str] = []
        for tenant, source in self._sources.items():
            try:
                page = source.read(self._clock() - _LOOKBACK)
            except DelegationPickupUnreadableError as exc:
                undecided.append(f"{tenant}:{exc}")
                continue
            judged = _judged(page.runs)
            if not judged:
                undecided.append(f"no-runs:{tenant}")
                continue
            newest = judged[: self._rules.consecutive_failures]
            if newest[0].terminal_ok:
                recovered.append(tenant)
            elif len(newest) == self._rules.consecutive_failures and not any(
                run.terminal_ok for run in newest
            ):
                alarms.append(self._alarm(tenant, newest))
        if alarms:
            outcome = EnumDelegationCheckTenantOutcome.ALARM
        elif undecided:
            outcome = EnumDelegationCheckTenantOutcome.INDETERMINATE
        else:
            outcome = EnumDelegationCheckTenantOutcome.OK
        delivered, failure = self._deliver(request, outcome, alarms, recovered)
        return ModelDelegationCheckTenantResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(f"{a.subject}: {a.detail}" for a in alarms),
            reasons=tuple(undecided),
            delivery=delivered,
            failure=failure,
        )

    def _alarm(
        self, tenant: str, newest: tuple[ModelDelegationPickupRun, ...]
    ) -> ModelLabAlarm:
        latest = newest[0]
        step = latest.terminal_failure_cause or "unrecorded"
        return ModelLabAlarm(
            condition=CONDITION,
            subject=tenant,
            detail=(
                f"check tenant {tenant} failed {len(newest)} runs in a row; "
                f"failing step: {step}; newest run {latest.written_at.isoformat()}"
            ),
        )

    def _deliver(
        self,
        request: ModelDelegationCheckTenantCommand,
        outcome: EnumDelegationCheckTenantOutcome,
        alarms: list[ModelLabAlarm],
        recovered: list[str],
    ) -> tuple[tuple[str, ...], str]:
        if self._delivery is None or not request.write:
            return (), ""
        result = self._delivery.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id=request.correlation_id,
                condition=CONDITION,
                outcome=EnumDeliveryCondition(outcome.value),
                alarms=tuple(alarms),
                cleared_subjects=tuple(recovered)
                if outcome is EnumDelegationCheckTenantOutcome.ALARM
                else (),
                evidence="; ".join(a.detail for a in alarms),
            )
        )
        lines = tuple(delivery.line() for delivery in result.deliveries)
        if result.outcome is EnumDeliveryOutcome.FAILED:
            return lines, f"delivery-failed: {result.failure}"
        return lines, ""


__all__: list[str] = [
    "CONDITION",
    "HandlerDelegationCheckTenantFailing",
    "events_for",
    "load_rules",
    "load_topics",
]
