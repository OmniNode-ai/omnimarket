# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-consumer-live condition: no live member serving the delegate-skill topic pages (OMN-27589).

On 2026-12-24 a Recreate roll left the dev bus with no consumer of the delegate-skill topic for almost nine
minutes, a delegation was refused, and no alarm said so: the delegation chain canary reads a workflow run, not
the broker. This reads the broker's consumer groups and their members' assignments. ALARM when no STABLE group of
the serving node has a member holding a partition of the topic; OK when one does. Other groups on the topic are
projections, which answer no delegation. INDETERMINATE when the broker was not read, when
it listed no group at all (a login with no right to describe groups is shown none), or when the serving node's
group is rebalancing, which hides its members' assignments.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    EnumDelegationConsumerLiveOutcome,
    ModelDelegationConsumerLiveCommand,
    ModelDelegationConsumerLiveResult,
    ModelDelegationConsumerLiveSettings,
    ModelTopicConsumers,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolTopicConsumerReader,
    TopicConsumersUnreadableError,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "delegation_consumer_live"
_LIVE_STATE = "STABLE"
_REBALANCING = frozenset({"PREPARING_REBALANCING", "COMPLETING_REBALANCING"})


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def load_settings(path: Traversable = CONTRACT) -> ModelDelegationConsumerLiveSettings:
    """The watched topic and the read bound from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelDelegationConsumerLiveSettings.model_validate(contract[CONDITION])


class HandlerDelegationConsumerLive:
    """Read the groups' members; alarm when none consumes the watched topic."""

    def __init__(
        self,
        *,
        settings: ModelDelegationConsumerLiveSettings,
        reader: ProtocolTopicConsumerReader,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._delivery = delivery

    def handle(
        self, request: ModelDelegationConsumerLiveCommand
    ) -> ModelDelegationConsumerLiveResult:
        topic = self._settings.topic
        owner = f"{self._settings.serving_service}.{self._settings.serving_node}"
        try:
            read = self._reader.read(topic, owner)
        except TopicConsumersUnreadableError as exc:
            return self._finish(
                request,
                EnumDelegationConsumerLiveOutcome.INDETERMINATE,
                ("broker-unreadable",),
                f"the broker's consumer groups could not be read: {exc}",
            )
        outcome, reasons, evidence = self._judge(topic, owner, read)
        return self._finish(request, outcome, reasons, evidence)

    def _judge(
        self, topic: str, owner: str, read: ModelTopicConsumers
    ) -> tuple[EnumDelegationConsumerLiveOutcome, tuple[str, ...], str]:
        live = [g for g in read.groups if g.state == _LIVE_STATE and g.topic_members]
        if live:
            named = ", ".join(f"{g.group} ({g.topic_members})" for g in live)
            return (
                EnumDelegationConsumerLiveOutcome.OK,
                (),
                f"{owner} consumes {topic}: {named}",
            )
        if not read.listed:
            return (
                EnumDelegationConsumerLiveOutcome.INDETERMINATE,
                ("no-group-listed",),
                "the broker listed no consumer group at all, so the login may not see them",
            )
        moving = [g.group for g in read.groups if g.state in _REBALANCING and g.members]
        if moving:
            return (
                EnumDelegationConsumerLiveOutcome.INDETERMINATE,
                ("rebalancing",),
                f"rebalancing, assignments not readable: {', '.join(moving)}",
            )
        return (
            EnumDelegationConsumerLiveOutcome.ALARM,
            ("no-live-member",),
            f"{owner} has no live member consuming {topic} "
            f"({read.listed} groups listed): a delegation is refused while this holds",
        )

    def _finish(
        self,
        request: ModelDelegationConsumerLiveCommand,
        outcome: EnumDelegationConsumerLiveOutcome,
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelDelegationConsumerLiveResult:
        subject = f"delegation-consumer:{self._settings.topic}"
        alarmed = outcome is EnumDelegationConsumerLiveOutcome.ALARM
        failure = ""
        if alarmed:
            failure = f"alarm:{CONDITION}"
        elif outcome is EnumDelegationConsumerLiveOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelDelegationConsumerLiveResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=(f"{subject}: {evidence}",) if alarmed else (),
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        if self._delivery is None or not request.write:
            return result
        try:
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(outcome.value),
                    alarms=(
                        (
                            ModelLabAlarm(
                                condition=CONDITION, subject=subject, detail=evidence
                            ),
                        )
                        if alarmed
                        else ()
                    ),
                    evidence=evidence,
                    cleared_subjects=(subject,)
                    if outcome is EnumDelegationConsumerLiveOutcome.OK
                    else (),
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            for d in reply.deliveries
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelDelegationConsumerLiveResult,
        entries: tuple[str, ...],
        failure: str,
    ) -> ModelDelegationConsumerLiveResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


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
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        ),
    ]


__all__ = [
    "CONDITION",
    "HandlerDelegationConsumerLive",
    "events_for",
    "load_settings",
    "load_topics",
]
