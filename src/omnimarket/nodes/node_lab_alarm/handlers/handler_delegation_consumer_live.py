# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-consumer-live condition: the delegate-skill topic has a live member, or it pages (OMN-27589).

On 2026-12-24 the lab's delegation member was gone from 20:44:21Z to 20:53:11Z and a delegation was refused
for want of a live consumer group, with no alarm. There is no hold bound here: one read with no live member
is ALARM, a broker that cannot be read is INDETERMINATE, and the delivery's episode rule posts once.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    EnumDelegationConsumerLiveFault,
    EnumDelegationConsumerLiveOutcome,
    ModelDelegationConsumerGroup,
    ModelDelegationConsumerLiveCommand,
    ModelDelegationConsumerLiveResult,
    ModelDelegationConsumerLiveSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationGroupsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolDelegationConsumerSource,
)

CONDITION = "delegation_consumer_live"


class HandlerDelegationConsumerLive:
    """Read the owning node's groups on the topic; alarm when none holds a live member."""

    def __init__(
        self,
        *,
        settings: ModelDelegationConsumerLiveSettings,
        source: ProtocolDelegationConsumerSource,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._source = source
        self._delivery = delivery

    def handle(
        self, request: ModelDelegationConsumerLiveCommand
    ) -> ModelDelegationConsumerLiveResult:
        if request.fault is EnumDelegationConsumerLiveFault.CONSUMER_ABSENT:
            return self._result(
                request,
                EnumDelegationConsumerLiveOutcome.ALARM,
                (),
                "injected: consumer-absent",
                reasons=("injected: consumer-absent",),
            )
        try:
            groups = self._source.read()
        except DelegationGroupsUnreadableError as exc:
            return self._deliver(
                request,
                self._result(
                    request,
                    EnumDelegationConsumerLiveOutcome.INDETERMINATE,
                    (),
                    f"the consumer groups could not be read: {exc}",
                    reasons=("groups-unreadable",),
                ),
            )
        listed = "; ".join(f"{g.group}: {g.state}/{g.members}" for g in groups)
        live = any(
            g.members > 0 and g.state in self._settings.live_states for g in groups
        )
        evidence = (
            f"{listed or 'no consumer group'} of {self._settings.consumer_node} on "
            f"{self._settings.topic}"
        )
        outcome = (
            EnumDelegationConsumerLiveOutcome.OK
            if live
            else EnumDelegationConsumerLiveOutcome.ALARM
        )
        return self._deliver(request, self._result(request, outcome, groups, evidence))

    def _result(
        self,
        request: ModelDelegationConsumerLiveCommand,
        outcome: EnumDelegationConsumerLiveOutcome,
        groups: tuple[ModelDelegationConsumerGroup, ...],
        evidence: str,
        *,
        reasons: tuple[str, ...] = (),
    ) -> ModelDelegationConsumerLiveResult:
        subject = f"delegation-consumer:{self._settings.topic}"
        alarms: tuple[str, ...] = ()
        failure = ""
        if outcome is EnumDelegationConsumerLiveOutcome.ALARM:
            alarms = (
                f"{subject}: no live member consumes the topic, so a delegation is "
                f"refused ({evidence})",
            )
            failure = f"alarm:{CONDITION}"
        elif outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        return ModelDelegationConsumerLiveResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            fault=request.fault,
            subject=subject,
            groups=groups,
            alarms=alarms,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )

    def _deliver(
        self,
        request: ModelDelegationConsumerLiveCommand,
        result: ModelDelegationConsumerLiveResult,
    ) -> ModelDelegationConsumerLiveResult:
        """Hand every read verdict to the delivery: an OK is what clears an open episode."""
        if self._delivery is None or not request.write:
            return result
        try:
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(
                        ModelLabAlarm(
                            condition=CONDITION,
                            subject=result.subject,
                            detail=line.removeprefix(f"{result.subject}: "),
                        )
                        for line in result.alarms
                    ),
                    evidence=result.evidence,
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            for d in reply.deliveries
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_failure(
        result: ModelDelegationConsumerLiveResult,
        entries: tuple[str, ...],
        failure: str,
    ) -> ModelDelegationConsumerLiveResult:
        joined = f"{result.failure}; {failure}" if result.failure else failure
        return result.model_copy(update={"delivery": entries, "failure": joined})


def events_for(
    result: ModelDelegationConsumerLiveResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "delegation_consumer_live_run_completed"
        if result.outcome is EnumDelegationConsumerLiveOutcome.OK
        else "delegation_consumer_live_run_failed"
    ]
    return [
        (topics["delegation_consumer_live_run_started"], {"correlation_id": cid}),
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "fault": result.fault.value,
                "subject": result.subject,
                "groups": [g.model_dump() for g in result.groups],
                "alarms": list(result.alarms),
                "reasons": list(result.reasons),
                "evidence": result.evidence,
                "failure": result.failure,
            },
        ),
    ]


__all__ = [
    "CONDITION",
    "HandlerDelegationConsumerLive",
    "events_for",
]
