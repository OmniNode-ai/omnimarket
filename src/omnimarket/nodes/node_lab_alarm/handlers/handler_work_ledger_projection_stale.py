# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work-ledger-projection-stale condition: the newest stored row is fresh and no stored row is late.

The age of the newest stored row is read from the live source, the work-ledger query node. A newest row older than the
overlay's bound, no row in the overlay's window, or a source that cannot be read is a breach: an unreadable source is
itself an alarm, never silence. The rule compares against the clock, never against a ledger file, so it reads the same
on every host (OMN-28167: the file it compared against stopped moving when the ledger moved to the bus, and the alarm's
one episode stayed open). A subject alarms only after its streak of consecutive breaching runs reaches the overlay's
persistence bound; before that the run is OK with a waiting reason. It measures the age of stored rows only, never the
liveness of the emit path or of the projection writer by themselves.

With the overlay's store delay set, a second subject counts the rows stored in the same window more than that
long after their own stamp, per writer: rows that arrive late while others flow leave the newest row fresh. Each
subject opens and ends its own delivery episode: a run ends only the episodes of the subjects it read inside their
bound, whatever the other subject reads.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_work_ledger_projection_stale import (
    EnumWorkLedgerProjectionStaleFault,
    EnumWorkLedgerProjectionStaleOutcome,
    ModelWorkLedgerProjectionStaleCommand,
    ModelWorkLedgerProjectionStaleResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelWorkLedgerProjectionStaleSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolGrowthStreakStore,
    ProtocolProjectionNewestReader,
)

CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"

CONDITION = "work_ledger_projection_stale"


def load_topics(path: Path = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


class HandlerWorkLedgerProjectionStale:
    """Read the newest row's age and the late stored rows; a subject alarms when its streak reaches the bound."""

    def __init__(
        self,
        *,
        settings: ModelWorkLedgerProjectionStaleSettings,
        projection: ProtocolProjectionNewestReader,
        streaks: ProtocolGrowthStreakStore,
        delivery: ProtocolAlarmDelivery | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._projection = projection
        self._streaks = streaks
        self._delivery = delivery
        self._clock = clock

    def handle(
        self, request: ModelWorkLedgerProjectionStaleCommand
    ) -> ModelWorkLedgerProjectionStaleResult:
        settings = self._settings
        subject = f"work-ledger-projection:{settings.projection_name}"
        if request.fault is EnumWorkLedgerProjectionStaleFault.PROJECTION_BEHIND:
            detail = (
                f"{settings.projection_name}'s newest row is (injected) older than its "
                f"declared bound of {settings.max_lag_seconds:g}s"
            )
            return self._finish(
                request,
                EnumWorkLedgerProjectionStaleOutcome.ALARM,
                subject,
                (),
                (f"{subject}: {detail}",),
                ("injected: projection-behind",),
                detail,
            )
        now = self._clock()
        since = now - timedelta(seconds=settings.projection_window_seconds)
        reading, breach, unread = self._newest_row(now, since)
        evidence = (
            f"{reading}; this measures the age of stored rows only and is not a "
            "liveness statement about the emit path or the projection writer"
        )
        checks = [(subject, reading, breach, unread)]
        limit = settings.max_store_delay_seconds
        if limit is None:
            evidence += (
                "; late stored rows were not checked: the overlay sets no store delay"
            )
        elif not unread:
            late_subject = f"work-ledger-late-rows:{settings.projection_name}"
            late_reading, late_breach, late_unread = self._late_rows(since, limit)
            checks.append((late_subject, late_reading, late_breach, late_unread))
            evidence += f"; {late_reading}"
        stored = self._streaks.load()
        readings: list[str] = []
        alarms: list[str] = []
        reasons: list[str] = []
        details: list[str] = []
        healthy: list[str] = []
        for name, found, breach_detail, failed in checks:
            readings.append(found)
            reasons.extend(failed)
            if breach_detail is None:
                stored.pop(name, None)
                healthy.append(name)
                continue
            details.append(breach_detail)
            stored[name] = stored.get(name, 0) + 1
            self._classify(name, stored[name], breach_detail, alarms, reasons)
        if request.write:
            self._streaks.save(stored)
        outcome = (
            EnumWorkLedgerProjectionStaleOutcome.ALARM
            if alarms
            else EnumWorkLedgerProjectionStaleOutcome.OK
        )
        return self._finish(
            request,
            outcome,
            subject,
            tuple(readings),
            tuple(alarms),
            tuple(reasons),
            "; ".join(details) or evidence,
            healthy=tuple(healthy),
            unconfirmed=len(healthy) < len(checks),
        )

    def _newest_row(
        self, now: datetime, since: datetime
    ) -> tuple[str, str | None, tuple[str, ...]]:
        """The newest-row check: its reading, its breach detail (None when inside the bound) and why unread."""
        settings = self._settings
        try:
            newest = self._projection.newest(since)
        except (
            Exception
        ) as exc:  # whatever stopped the read, an unread source is never healthy
            return (
                "the live ledger source could not be read",
                f"the newest stored row of {settings.projection_name} could not be read "
                f"({type(exc).__name__}: {exc}); a source that cannot be read is not a healthy one",
                ("projection-unreadable",),
            )
        if newest is None:
            reading = (
                f"{settings.projection_name} holds no row since {since.isoformat()}"
            )
            return (
                reading,
                f"{reading}: nothing was stored in the last {settings.projection_window_seconds:g}s",
                (),
            )
        age = (now - newest).total_seconds()
        reading = (
            f"newest stored row at {newest.isoformat()}, "
            f"age {age:.0f}s (bound {settings.max_lag_seconds:g}s)"
        )
        if age <= settings.max_lag_seconds:
            return reading, None, ()
        return (
            reading,
            f"the newest stored row of {settings.projection_name} is {age:.0f}s old, past its "
            f"declared bound of {settings.max_lag_seconds:g}s: {reading}. Consumer-group lag can "
            "read 0 through this: nothing new reaching the topics looks caught up from the broker's side",
            (),
        )

    def _late_rows(
        self, since: datetime, limit: float
    ) -> tuple[str, str | None, tuple[str, ...]]:
        """The late-row check over the rows stored since ``since``, in the shape of ``_newest_row``."""
        name = self._settings.projection_name
        try:
            writers = self._projection.late_writers(since, limit)
        except Exception as exc:  # an unread source is never healthy
            return (
                "the late stored rows could not be read",
                f"the late stored rows of {name} could not be read ({type(exc).__name__}: {exc}); "
                "a source that cannot be read is not a healthy one",
                ("late-rows-unreadable",),
            )
        total = sum(w.rows for w in writers)
        reading = f"{total} rows stored more than {limit:g}s after their own time"
        if not total:
            return reading, None, ()
        named = ", ".join(
            f"{w.writer} {w.rows} (worst {w.max_delay_seconds:.0f}s)" for w in writers
        )
        return reading, f"{name} has {reading}, by writer: {named}", ()

    def _classify(
        self,
        subject: str,
        streak: int,
        detail: str,
        alarms: list[str],
        reasons: list[str],
    ) -> None:
        bound = self._settings.persistence.persist_runs
        if streak >= bound:
            alarms.append(f"{subject}: {detail}")
        else:
            reasons.append(f"waiting:{subject}: run {streak} of {bound}")

    def _finish(
        self,
        request: ModelWorkLedgerProjectionStaleCommand,
        outcome: EnumWorkLedgerProjectionStaleOutcome,
        subject: str,
        readings: tuple[str, ...],
        alarms: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
        *,
        healthy: tuple[str, ...] = (),
        unconfirmed: bool = False,
    ) -> ModelWorkLedgerProjectionStaleResult:
        failure = ""
        if outcome is EnumWorkLedgerProjectionStaleOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumWorkLedgerProjectionStaleOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelWorkLedgerProjectionStaleResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            fault=request.fault,
            subject=subject,
            readings=readings,
            alarms=alarms,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result, healthy, unconfirmed)

    def _deliver(
        self,
        request: ModelWorkLedgerProjectionStaleCommand,
        result: ModelWorkLedgerProjectionStaleResult,
        healthy: tuple[str, ...],
        unconfirmed: bool,
    ) -> ModelWorkLedgerProjectionStaleResult:
        """Hand the verdict to the alarm delivery; a probe and a drill never deliver.

        An INDETERMINATE or OK verdict is handed over too, as HandlerBrokerLag does: an OK is what
        clears an episode that an alarm opened. An OK clears every subject's episode, so a run with a
        breaching subject still waiting for its streak is handed over as INDETERMINATE, and ``healthy``
        names the subjects whose episodes end. A delivery that fails or cannot run is named in the
        result's failure, so the run ends as an alarm meanwhile.
        """
        if (
            self._delivery is None
            or not request.write
            or request.fault is not EnumWorkLedgerProjectionStaleFault.NONE
        ):
            return result
        try:
            typed = []
            for line in result.alarms:
                s, sep, d = line.partition(": ")
                if not sep:
                    raise ValueError(
                        f"alarm line {line!r} names no subject before ': '"
                    )
                typed.append(ModelLabAlarm(condition=CONDITION, subject=s, detail=d))
            verdict = EnumDeliveryCondition(result.outcome.value)
            if verdict is EnumDeliveryCondition.OK and unconfirmed:
                verdict = EnumDeliveryCondition.INDETERMINATE
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=verdict,
                    alarms=tuple(typed),
                    evidence=result.evidence,
                    cleared_subjects=healthy,
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(d.line() for d in reply.deliveries)
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelWorkLedgerProjectionStaleResult,
        entries: tuple[str, ...],
        failure: str,
    ) -> ModelWorkLedgerProjectionStaleResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelWorkLedgerProjectionStaleResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    chain: list[tuple[str, dict[str, object]]] = [
        (topics["work_ledger_projection_stale_run_started"], {"correlation_id": cid})
    ]
    final = topics[
        "work_ledger_projection_stale_run_completed"
        if result.outcome is EnumWorkLedgerProjectionStaleOutcome.OK
        else "work_ledger_projection_stale_run_failed"
    ]
    chain.append(
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "fault": result.fault.value,
                "subject": result.subject,
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        )
    )
    return chain


__all__ = [
    "CONDITION",
    "HandlerWorkLedgerProjectionStale",
    "events_for",
    "load_topics",
]
