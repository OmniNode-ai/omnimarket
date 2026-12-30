# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation queue-wait condition: a receipt whose queue wait dwarfs its execution time (OMN-19132).

Queue wait is the time from the command being published to a handler picking it up, so while no consumer exists it
accumulates the outage as the caller sees it. A receipt modified inside the window breaches when its
``queue_wait_ms`` is above the overlay's ``queue_wait_above_ms`` and its ``execution_duration_ms`` is below
``execution_below_ms``. Both are needed: a slow inference has a long execution time and is not this defect.

The second reading (AC8) is the share of delegation runs of every machine, over the settings' window, that waited
longer than a bound for their pick-up, read from the declared decisions exposure. It alarms when the share passes a
second bound; a full service shows there while every single run is long enough to pass the first reading. Without
bounds in the settings it says so and raises nothing.

The two readings are one condition: the delivery gets one subject, so an episode posts once however many readings
or receipts breach, and clears when a later run reads OK. A run with nothing to judge reads NO_EVIDENCE, not OK,
and hands the delivery nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from importlib import resources
from importlib.resources.abc import Traversable

import httpx
import yaml
from pydantic import ValidationError

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    EnumDelegationQueueWaitOutcome,
    EnumPickupWaitReading,
    ModelDelegationPickupPage,
    ModelDelegationPickupRun,
    ModelDelegationQueueWaitCommand,
    ModelDelegationQueueWaitResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelDelegationPickupWaitSettings,
    ModelDelegationQueueWaitSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationPickupUnreadableError,
    DelegationReceiptsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolDelegationPickupSource,
    ProtocolDelegationReceiptSource,
    ProtocolRunRecordStore,
    RunRecordUnwritableError,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "delegation_queue_wait"

#: The one delivery subject of the condition, whichever reading breaches.
SUBJECT = "delegation:pickup-wait"


#: Only rows of this data_source count; experiment and seeded rows are left out.
_REAL = "real"


class HttpDelegationPickupSource:
    """``GET /projection/{exposure}`` on the projection API the settings name.

    Every machine's delegation terminals are projected into the one exposure, so this reading does not depend on the
    receipts of the host the check runs on. The page is the exposure's newest rows, at its own declared row limit.
    """

    def __init__(
        self,
        *,
        url_reader: Callable[[], str],
        exposure: str,
        tenant: str,
        timeout_seconds: float,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url_reader = url_reader
        self._exposure = exposure
        self._tenant = tenant
        self._timeout_seconds = timeout_seconds
        self._transport = transport

    def read(self, since: datetime) -> ModelDelegationPickupPage:
        try:
            url = self._url_reader()
        except Exception as exc:  # any settings failure is one fact: no address
            raise DelegationPickupUnreadableError(
                f"projection-address-unread:{type(exc).__name__}"
            ) from None
        try:
            with httpx.Client(
                base_url=url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                response = client.get(
                    f"/projection/{self._exposure}",
                    params={"tenant": self._tenant},
                )
                if response.status_code != 200:
                    raise DelegationPickupUnreadableError(
                        f"projection-read-http-{response.status_code}"
                    )
                body = response.json()
            rows = body["rows"]
            truncated = bool(body["truncated"])
            written = [datetime.fromisoformat(row["written_at"]) for row in rows]
            runs = tuple(
                ModelDelegationPickupRun(
                    queue_wait_ms=row["queue_wait_ms"],
                    written_at=at,
                    terminal_ok=row.get("terminal_ok"),
                    terminal_failure_cause=row.get("terminal_failure_cause"),
                )
                for row, at in zip(rows, written, strict=True)
                if row["data_source"] == _REAL
            )
            partial = truncated and bool(written) and min(written) >= since
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            ValidationError,
        ) as exc:
            raise DelegationPickupUnreadableError(
                f"projection-read-failed:{type(exc).__name__}"
            ) from None
        return ModelDelegationPickupPage(runs=runs, partial=partial)


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def load_pickup_exposure(path: Traversable = CONTRACT) -> str:
    """The projection exposure the pick-up wait reading reads, from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return str(contract["pickup_wait_reading"]["exposure"])


def judge_pickup_wait(
    runs: tuple[ModelDelegationPickupRun, ...],
    now: datetime,
    settings: ModelDelegationPickupWaitSettings,
) -> tuple[EnumPickupWaitReading, str]:
    """The share of the window's measured runs that waited longer than the bound, against the second bound."""
    cutoff = now - timedelta(seconds=settings.window_seconds)
    waits = [
        run.queue_wait_ms
        for run in runs
        if run.written_at >= cutoff and run.queue_wait_ms is not None
    ]
    window = f"window_seconds={settings.window_seconds:g}"
    if not waits:
        return EnumPickupWaitReading.NO_EVIDENCE, f"{window} runs=0"
    over = sum(1 for wait in waits if wait > settings.wait_above_ms)
    share = over / len(waits)
    line = (
        f"{window} runs={len(waits)} waited_over={over} share={share:.3f} "
        f"longest_wait_ms={max(waits)}"
    )
    reading = (
        EnumPickupWaitReading.OVER
        if share > settings.share_above
        else EnumPickupWaitReading.UNDER
    )
    return reading, line


class HandlerDelegationQueueWait:
    """Judge each recent receipt's queue wait against its execution time."""

    def __init__(
        self,
        *,
        settings: ModelDelegationQueueWaitSettings,
        source: ProtocolDelegationReceiptSource,
        records: ProtocolRunRecordStore | None,
        pickup: ProtocolDelegationPickupSource | None,
        delivery: ProtocolAlarmDelivery | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._settings = settings
        self._source = source
        self._records = records
        self._pickup = pickup
        self._delivery = delivery
        self._clock = clock

    def handle(
        self, request: ModelDelegationQueueWaitCommand
    ) -> ModelDelegationQueueWaitResult:
        settings = self._settings
        now = self._clock()
        readings_failure = ""
        try:
            readings = self._source.recent(
                now.timestamp() - settings.recent_window_seconds
            )
        except DelegationReceiptsUnreadableError as exc:
            readings, readings_failure = (), str(exc)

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
        pickup_reading, pickup_evidence = self._read_pickup(now)
        if pickup_reading is EnumPickupWaitReading.OVER:
            alarms.insert(0, f"pickup-wait: {pickup_evidence}")
        evidence = f"{evidence}; pickup-wait {pickup_reading.value} {pickup_evidence}"

        reasons: tuple[str, ...] = ()
        if alarms:
            outcome = EnumDelegationQueueWaitOutcome.ALARM
        elif pickup_reading is EnumPickupWaitReading.UNREADABLE:
            outcome = EnumDelegationQueueWaitOutcome.INDETERMINATE
            reasons = (pickup_evidence,)
        elif readings_failure:
            outcome = EnumDelegationQueueWaitOutcome.INDETERMINATE
            reasons = (readings_failure,)
        elif pickup_reading is EnumPickupWaitReading.NO_EVIDENCE:
            outcome = EnumDelegationQueueWaitOutcome.NO_EVIDENCE
            reasons = ("no delegation run in the pick-up window",)
        elif evaluated or pickup_reading is EnumPickupWaitReading.UNDER:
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
        result = ModelDelegationQueueWaitResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            evaluated=evaluated,
            unmeasured=unmeasured,
            unreadable=unreadable,
            alarms=tuple(alarms),
            reasons=reasons,
            evidence=evidence,
            failure=failure,
            pickup_reading=pickup_reading,
            pickup_evidence=pickup_evidence,
        )
        return self._record(request, now, self._deliver(request, result))

    def _read_pickup(self, now: datetime) -> tuple[EnumPickupWaitReading, str]:
        settings = self._settings.pickup_wait
        if settings is None:
            return EnumPickupWaitReading.NO_BOUND, "no bound set in the settings"
        if self._pickup is None:
            return EnumPickupWaitReading.UNREADABLE, "no pick-up source"
        try:
            page = self._pickup.read(now - timedelta(seconds=settings.window_seconds))
        except DelegationPickupUnreadableError as exc:
            return EnumPickupWaitReading.UNREADABLE, str(exc)
        reading, line = judge_pickup_wait(page.runs, now, settings)
        if page.partial:
            line = f"{line} partial=newest-page-only"
        return reading, line

    def _deliver(
        self,
        request: ModelDelegationQueueWaitCommand,
        result: ModelDelegationQueueWaitResult,
    ) -> ModelDelegationQueueWaitResult:
        """Hand one subject to the alarm delivery; a probe and a run with nothing to judge hand it nothing."""
        if (
            self._delivery is None
            or not request.write
            or result.outcome is EnumDelegationQueueWaitOutcome.NO_EVIDENCE
        ):
            return result
        alarms: tuple[ModelLabAlarm, ...] = ()
        if result.alarms:
            # The first line is the share when it breaches, else the first receipt; the rest are counted.
            more = len(result.alarms) - 1
            detail = result.alarms[0] + (
                "" if not more else f"; {result.alarms[1]}; lines={len(result.alarms)}"
            )
            alarms = (
                ModelLabAlarm(condition=CONDITION, subject=SUBJECT, detail=detail),
            )
        try:
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=alarms,
                    evidence=result.evidence,
                )
            )
        except (ValueError, OSError) as exc:
            return _with_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(d.line() for d in reply.deliveries)
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return _with_failure(result, entries, f"delivery-failed:{reply.failure}")
        return result.model_copy(update={"delivery": entries})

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


def _with_failure(
    result: ModelDelegationQueueWaitResult, entries: tuple[str, ...], failure: str
) -> ModelDelegationQueueWaitResult:
    return result.model_copy(
        update={
            "delivery": entries,
            "failure": f"{result.failure}; {failure}" if result.failure else failure,
        }
    )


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
    "HttpDelegationPickupSource",
    "events_for",
    "judge_pickup_wait",
    "load_pickup_exposure",
    "load_topics",
]
