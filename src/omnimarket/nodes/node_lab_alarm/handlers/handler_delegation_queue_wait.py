# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation queue-wait condition: a receipt whose queue wait dwarfs its execution time (OMN-19132).

Queue wait is the time from the command being published to a handler picking it up, so while no consumer exists it
accumulates the outage as the caller sees it. A receipt modified inside the window breaches when its
``queue_wait_ms`` is above the overlay's ``queue_wait_above_ms`` and its ``execution_duration_ms`` is below
``execution_below_ms``. Both are needed: a slow inference has a long execution time and is not this defect.

A run that finds no receipt carrying both figures reads NO_EVIDENCE, not OK: a window in which nobody delegated
says nothing about the consumer. The handler takes no delivery port, so nothing is posted anywhere.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    EnumDelegationQueueWaitOutcome,
    ModelDelegationQueueWaitCommand,
    ModelDelegationQueueWaitResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelDelegationQueueWaitSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationReceiptsUnreadableError,
    ProtocolDelegationReceiptSource,
    ProtocolRunRecordStore,
    RunRecordUnwritableError,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "delegation_queue_wait"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


class HandlerDelegationQueueWait:
    """Judge each recent receipt's queue wait against its execution time."""

    def __init__(
        self,
        *,
        settings: ModelDelegationQueueWaitSettings,
        source: ProtocolDelegationReceiptSource,
        records: ProtocolRunRecordStore | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._source = source
        self._records = records
        self._clock = clock

    def handle(
        self, request: ModelDelegationQueueWaitCommand
    ) -> ModelDelegationQueueWaitResult:
        settings = self._settings
        now = self._clock()
        try:
            readings = self._source.recent(
                now.timestamp() - settings.recent_window_seconds
            )
        except DelegationReceiptsUnreadableError as exc:
            return self._record(
                request,
                now,
                ModelDelegationQueueWaitResult(
                    correlation_id=request.correlation_id,
                    outcome=EnumDelegationQueueWaitOutcome.INDETERMINATE,
                    evaluated=0,
                    unmeasured=0,
                    unreadable=0,
                    alarms=(),
                    reasons=(str(exc),),
                    evidence=str(exc),
                    failure=f"indeterminate:{exc}",
                ),
            )

        evaluated = unmeasured = unreadable = 0
        alarms: list[str] = []
        for reading in readings:
            queue_wait = reading.queue_wait_ms
            execution = reading.execution_duration_ms
            if reading.unreadable:
                unreadable += 1
            elif queue_wait is None or execution is None:
                unmeasured += 1
            else:
                evaluated += 1
                if (
                    queue_wait > settings.queue_wait_above_ms
                    and execution < settings.execution_below_ms
                ):
                    alarms.append(
                        f"run:{reading.run_id}: queue_wait_ms={queue_wait} "
                        f"execution_duration_ms={execution} receipt={reading.path}"
                    )

        evidence = (
            f"evaluated={evaluated} breaching={len(alarms)} unmeasured={unmeasured} "
            f"unreadable={unreadable} window_seconds={settings.recent_window_seconds:g} "
            f"runs_dir={settings.runs_dir}"
        )
        reasons: tuple[str, ...] = ()
        if alarms:
            outcome = EnumDelegationQueueWaitOutcome.ALARM
        elif evaluated:
            outcome = EnumDelegationQueueWaitOutcome.OK
        elif unreadable:
            outcome = EnumDelegationQueueWaitOutcome.INDETERMINATE
            reasons = (f"every judgeable receipt was unreadable: {unreadable}",)
        else:
            outcome = EnumDelegationQueueWaitOutcome.NO_EVIDENCE
            reasons = ("no recent receipt carries both figures",)
        failure = ""
        if outcome is EnumDelegationQueueWaitOutcome.ALARM:
            failure = f"alarm:{CONDITION}"
        elif outcome is EnumDelegationQueueWaitOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        return self._record(
            request,
            now,
            ModelDelegationQueueWaitResult(
                correlation_id=request.correlation_id,
                outcome=outcome,
                evaluated=evaluated,
                unmeasured=unmeasured,
                unreadable=unreadable,
                alarms=tuple(alarms),
                reasons=reasons,
                evidence=evidence,
                failure=failure,
            ),
        )

    def _record(
        self,
        request: ModelDelegationQueueWaitCommand,
        now: datetime,
        result: ModelDelegationQueueWaitResult,
    ) -> ModelDelegationQueueWaitResult:
        """Append the run to the verdict record, so a run that judged nothing differs from a run that never happened."""
        if self._records is None or not request.write:
            return result
        said = result.evidence
        if result.alarms:
            said = f"{said}; " + "; ".join(result.alarms)
        try:
            self._records.append(
                {
                    "finished_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "reports": [
                        {
                            "condition": CONDITION,
                            "outcome": result.outcome.value,
                            "evidence": said,
                        }
                    ],
                }
            )
        except RunRecordUnwritableError as exc:
            return result.model_copy(update={"failure": f"record-unwritable:{exc}"})
        return result


def events_for(
    result: ModelDelegationQueueWaitResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    failed = result.outcome in (
        EnumDelegationQueueWaitOutcome.ALARM,
        EnumDelegationQueueWaitOutcome.INDETERMINATE,
    )
    final = topics[
        "delegation_queue_wait_run_failed"
        if failed
        else "delegation_queue_wait_run_completed"
    ]
    return [
        (topics["delegation_queue_wait_run_started"], {"correlation_id": cid}),
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "evaluated": result.evaluated,
                "alarms": list(result.alarms),
                "failure": result.failure,
            },
        ),
    ]


__all__ = [
    "CONDITION",
    "HandlerDelegationQueueWait",
    "events_for",
    "load_topics",
]
