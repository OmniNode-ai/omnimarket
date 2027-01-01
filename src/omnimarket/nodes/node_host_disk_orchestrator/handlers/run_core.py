# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One host disk run: read, decide, send the commands, alarm, and later close with the collected results (OMN-23866).

A run starts when the schedule is due or a host reports it is low. It reads each host's newest reading, asks the
decision compute (in process) what to do, and returns the typed command envelopes, one slack-publish envelope per
alarm, and, when no command went out, the run record at once. Otherwise the run stays open in the run book until each
command has its typed result or failure, or its deadline passes: an unanswered command is recorded as
``no_result_by_deadline``, never dropped.

Under the decision's fill rule a run also records one pass outcome per host, and a failed pass alarms (OMN-28167). Both
are decided by the disk decision compute.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Literal

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.models.model_host_disk_decision import (
    ModelHostDiskAlarm,
    ModelHostDiskDecisionRequest,
    ModelHostDiskPolicy,
)
from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskRunOutcome,
    ModelHostDiskEvictRequested,
    ModelHostDiskOrchestratorOverlay,
    ModelHostDiskRunCompleted,
)
from omnimarket.nodes.node_host_disk_decision_compute.handlers.handler_host_disk_decision import (
    decide_closed_run,
    decide_host_disk,
    decide_run_passes,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.contract_config import (
    evict_requested_topic,
    run_completed_topic,
    slack_publish_topic,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.model_slack_command import (
    ModelHostDiskSlackCommand,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.run_state import (
    HostDiskOrchestratorState,
    OpenRun,
    summarise,
)

Trigger = Literal["scheduled", "low_disk"]
Envelope = ModelEventEnvelope[object]


def _envelope(payload: object, correlation_id: uuid.UUID, topic: str) -> Envelope:
    return ModelEventEnvelope(
        payload=payload, correlation_id=correlation_id, event_type=topic
    )


def _alarm_envelopes(
    alarms: tuple[ModelHostDiskAlarm, ...],
    channel: str,
    at: datetime,
    correlation_id: uuid.UUID,
) -> tuple[Envelope, ...]:
    """One slack-publish envelope per alarm, keyed to the hour so a repeat inside it is the same message."""
    hour = at.strftime("%Y-%m-%dT%H")
    return tuple(
        _envelope(
            ModelHostDiskSlackCommand(
                channel=channel,
                text=f"[host-disk] {a.kind.value}: {a.detail}",
                idempotency_key=f"{a.idempotency_key}|{hour}",
                correlation_id=correlation_id,
            ),
            correlation_id,
            slack_publish_topic(),
        )
        for a in alarms
    )


def start_run(
    state: HostDiskOrchestratorState,
    overlay: ModelHostDiskOrchestratorOverlay,
    policy: ModelHostDiskPolicy,
    *,
    now: datetime,
    trigger: Trigger,
    run_key: str,
) -> tuple[Envelope, ...]:
    """Start one run; return the envelopes to publish."""
    now = now.astimezone(UTC)
    run_id = f"{overlay.job_id}-{run_key}"
    correlation_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"omnimarket:host-disk-run:{run_id}"
    )
    readings = state.rows.snapshot()
    try:
        decision = decide_host_disk(
            ModelHostDiskDecisionRequest(now=now, policy=policy, readings=readings)
        )
    except ValidationError as exc:
        refused = ModelHostDiskRunCompleted(
            run_id=run_id,
            trigger=trigger,
            started_at=now,
            finished_at=now,
            practice_mode=overlay.practice_mode,
            outcome=EnumHostDiskRunOutcome.POLICY_REFUSED,
            detail=f"policy refused: {len(exc.errors())} error(s): "
            + "; ".join(str(e.get("msg", "")) for e in exc.errors())[:1500],
        )
        return (_envelope(refused, correlation_id, run_completed_topic()),)
    deadline = now + timedelta(seconds=overlay.result_deadline_seconds)
    requests = tuple(
        ModelHostDiskEvictRequested(
            run_id=run_id,
            idempotency_key=c.idempotency_key,
            practice_mode=overlay.practice_mode,
            deadline_at=deadline,
            command=c,
        )
        for c in decision.commands
    )
    alarm_envelopes = _alarm_envelopes(
        decision.alarms, overlay.alarm_channel, now, correlation_id
    )
    run = ModelHostDiskRunCompleted(
        run_id=run_id,
        trigger=trigger,
        started_at=now,
        finished_at=now,
        practice_mode=overlay.practice_mode,
        outcome=EnumHostDiskRunOutcome.NOTHING_DUE,
        readings=summarise(
            readings, {r.host_name: policy.volume_for(r.host_name) for r in readings}
        ),
        decision=decision,
        commands=requests,
        alarms_sent=decision.alarms,
    )
    command_envelopes = tuple(
        _envelope(r, correlation_id, evict_requested_topic()) for r in requests
    )
    if not requests:
        run, full = decide_run_passes(run)
        return (
            *alarm_envelopes,
            *_alarm_envelopes(full, overlay.alarm_channel, now, correlation_id),
            _envelope(run, correlation_id, run_completed_topic()),
        )
    state.runs.open(
        OpenRun(run=run, deadline_at=deadline, alarm_channel=overlay.alarm_channel)
    )
    return (*command_envelopes, *alarm_envelopes)


def close_run(open_run: OpenRun, *, finished_at: datetime) -> tuple[Envelope, ...]:
    """Close an open run: the alarms of its failed passes, then its record."""
    closed, full = decide_closed_run(
        open_run.run,
        open_run.outcomes,
        deadline_at=open_run.deadline_at,
        finished_at=finished_at.astimezone(UTC),
    )
    correlation_id = uuid.uuid5(
        uuid.NAMESPACE_URL, f"omnimarket:host-disk-run:{closed.run_id}"
    )
    return (
        *_alarm_envelopes(
            full, open_run.alarm_channel, closed.finished_at, correlation_id
        ),
        _envelope(closed, correlation_id, run_completed_topic()),
    )
