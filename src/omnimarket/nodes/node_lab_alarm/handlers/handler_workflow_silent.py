# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The workflow-silent condition: a watched workflow with no successful run inside its bound (OMN-21895).

Each workflow the overlay lists is one subject. It breaches when none of its completed runs of the
admitted events concluded success more recently than its max_age_seconds. A subject alarms once its
streak of breaching runs reaches the persistence bound, and the delivery's episode rule posts it once
until a good read clears it. An unreadable run list is INDETERMINATE, never OK.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_workflow_silent import (
    EnumWorkflowSilentOutcome,
    ModelWorkflowSilentCommand,
    ModelWorkflowSilentResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelWatchedWorkflow,
    ModelWorkflowSilentSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    CanaryRunsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolCanaryRunSource,
    ProtocolGrowthStreakStore,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "workflow_silent"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


class HandlerWorkflowSilent:
    """Read each watched workflow's completed runs; a silent one alarms."""

    def __init__(
        self,
        *,
        settings: ModelWorkflowSilentSettings,
        sources: Callable[[ModelWatchedWorkflow], ProtocolCanaryRunSource],
        streaks: ProtocolGrowthStreakStore,
        delivery: ProtocolAlarmDelivery | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._sources = sources
        self._streaks = streaks
        self._delivery = delivery
        self._clock = clock

    def handle(self, request: ModelWorkflowSilentCommand) -> ModelWorkflowSilentResult:
        now = self._clock()
        bound_runs = self._settings.persistence.persist_runs
        stored = self._streaks.load()
        readings: list[str] = []
        alarms: list[str] = []
        waiting: list[str] = []
        unread: list[str] = []
        for watched in self._settings.workflows:
            subject = (
                f"workflow:{watched.repository} {watched.workflow}@{watched.branch}"
            )
            try:
                runs = self._sources(watched).read()
            except CanaryRunsUnreadableError as exc:
                unread.append(f"runs-unreadable:{subject}: {exc}")
                continue
            succeeded = [
                r
                for r in runs
                if r.status == "completed"
                and r.conclusion == "success"
                and r.event in watched.events
            ]
            newest = max(succeeded, key=lambda r: r.created_at, default=None)
            if newest is not None:
                age = (now - newest.created_at).total_seconds()
                last = (
                    f"newest successful run {newest.id} was created "
                    f"{newest.created_at.isoformat()}"
                )
                if age <= watched.max_age_seconds:
                    readings.append(f"{subject}: {last}")
                    stored.pop(subject, None)
                    continue
            else:
                last = (
                    f"no successful run was found in the newest {watched.per_page} "
                    f"completed runs of {', '.join(watched.events)}"
                )
            readings.append(f"{subject}: {last}")
            stored[subject] = stored.get(subject, 0) + 1
            if stored[subject] >= bound_runs:
                alarms.append(
                    f"{subject}: no successful run inside "
                    f"{watched.max_age_seconds:g}s: {last}"
                )
            else:
                waiting.append(
                    f"waiting:{subject}: run {stored[subject]} of {bound_runs}"
                )
        if request.write:
            self._streaks.save(stored)
        if alarms:
            outcome = EnumWorkflowSilentOutcome.ALARM
            failure = f"alarm:{CONDITION}"
        elif unread:
            outcome = EnumWorkflowSilentOutcome.INDETERMINATE
            failure = "indeterminate:" + ";".join(unread)
        else:
            outcome = EnumWorkflowSilentOutcome.OK
            failure = ""
        result = ModelWorkflowSilentResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            readings=tuple(readings),
            alarms=tuple(alarms),
            reasons=tuple(unread + waiting),
            evidence="; ".join(readings),
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self,
        request: ModelWorkflowSilentCommand,
        result: ModelWorkflowSilentResult,
    ) -> ModelWorkflowSilentResult:
        """Hand the verdict to the alarm delivery; a probe never delivers. An OK clears an open episode."""
        if self._delivery is None or not request.write:
            return result
        try:
            typed = []
            for line in result.alarms:
                subject, _, detail = line.partition(": ")
                typed.append(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
                )
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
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
        result: ModelWorkflowSilentResult, entries: tuple[str, ...], failure: str
    ) -> ModelWorkflowSilentResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelWorkflowSilentResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "workflow_silent_run_completed"
        if result.outcome is EnumWorkflowSilentOutcome.OK
        else "workflow_silent_run_failed"
    ]
    return [
        (topics["workflow_silent_run_started"], {"correlation_id": cid}),
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "alarms": list(result.alarms),
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        ),
    ]


__all__ = ["CONDITION", "HandlerWorkflowSilent", "events_for", "load_topics"]
