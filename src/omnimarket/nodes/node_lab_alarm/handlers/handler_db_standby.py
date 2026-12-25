# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The db-standby condition: the database standby is connected and near, and no slot piles up log (OMN-28366).

The primary alone is read. Three kinds of subject:

- ``standby:<slot>``: the declared standby's slot is missing, has lost (or is about to lose) log it needs, is not
  connected, or is further behind than ``max_behind_bytes``.
- ``retained-wal:<slot>``: any slot, the declared one or an orphan, makes the primary keep more log than
  ``max_retained_wal_bytes``. This is what fills the primary's disk while a standby is stopped.
- ``wal-bound``: ``max_slot_wal_keep_size`` is unbounded, so nothing stops a stopped standby from filling the disk.

A subject alarms after its breach lasts ``persist_runs`` consecutive runs. Settings or a primary that cannot be read,
or a "primary" that answers as a standby, are INDETERMINATE: unread is never healthy.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    EnumDbStandbyOutcome,
    ModelDbPrimaryReading,
    ModelDbStandbyCommand,
    ModelDbStandbyResult,
    ModelDbStandbySettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DbStandbyUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolDbPrimaryReader,
    ProtocolDbStandbySettingsSource,
    ProtocolGrowthStreakStore,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "db_standby"

#: The slot states in which the primary has removed, or is about to remove, log the standby needs.
_LOG_GONE = ("lost", "unreserved")


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _size(count: int | None) -> str:
    if count is None:
        return "unknown"
    return f"{count / 1024**3:.2f} GiB ({count} bytes)"


def breaches_of(
    reading: ModelDbPrimaryReading, settings: ModelDbStandbySettings
) -> dict[str, str]:
    """Each breaching subject and what it says."""
    found: dict[str, str] = {}
    name = settings.slot_name
    slot = next((s for s in reading.slots if s.slot_name == name), None)
    subject = f"standby:{name}"
    if slot is None:
        found[subject] = (
            f"the primary has no replication slot {name}, so no standby is being kept up to date"
        )
    elif slot.wal_status in _LOG_GONE:
        found[subject] = (
            f"slot {name} is {slot.wal_status}: the primary no longer keeps the log the standby needs, "
            "so the standby has to be copied again"
        )
    elif not slot.active:
        found[subject] = (
            f"the standby is not connected to slot {name}; the primary keeps {_size(slot.retained_bytes)} "
            "of log for it"
        )
    else:
        behind = max(slot.retained_bytes or 0, slot.replay_behind_bytes or 0)
        if behind > settings.max_behind_bytes:
            found[subject] = (
                f"the standby on slot {name} is {_size(behind)} behind, over its limit of "
                f"{_size(settings.max_behind_bytes)}"
            )
    for each in reading.slots:
        if (each.retained_bytes or 0) > settings.max_retained_wal_bytes:
            found[f"retained-wal:{each.slot_name}"] = (
                f"the primary keeps {_size(each.retained_bytes)} of log for slot {each.slot_name} "
                f"({'connected' if each.active else 'not connected'}), over its limit of "
                f"{_size(settings.max_retained_wal_bytes)}; this can fill the primary's disk"
            )
    if reading.slot_wal_keep_bytes is None:
        found["wal-bound"] = (
            "max_slot_wal_keep_size is unbounded on the primary, so a stopped standby can fill its disk"
        )
    return found


def _reading_lines(reading: ModelDbPrimaryReading) -> tuple[str, ...]:
    bound = (
        "unbounded"
        if reading.slot_wal_keep_bytes is None
        else _size(reading.slot_wal_keep_bytes)
    )
    lines = [f"max_slot_wal_keep_size {bound}"]
    lines.extend(
        f"slot {s.slot_name}: active={s.active} wal_status={s.wal_status} retained={_size(s.retained_bytes)} "
        f"replay_behind={'not visible to this login' if s.replay_behind_bytes is None else _size(s.replay_behind_bytes)}"
        for s in reading.slots
    )
    return tuple(lines)


class HandlerDbStandby:
    """Read the primary once and judge the standby, the retained log and the bound."""

    def __init__(
        self,
        *,
        settings_source: ProtocolDbStandbySettingsSource,
        reader: ProtocolDbPrimaryReader,
        streaks: Callable[[Path], ProtocolGrowthStreakStore],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings_source = settings_source
        self._reader = reader
        self._streaks = streaks
        self._delivery = delivery

    def handle(self, request: ModelDbStandbyCommand) -> ModelDbStandbyResult:
        try:
            settings = self._settings_source.read()
        except DbStandbyUnreadableError as exc:
            return self._unread(request, "settings-unreadable", str(exc))
        try:
            reading = self._reader.read(settings)
        except DbStandbyUnreadableError as exc:
            return self._unread(request, "primary-unreadable", str(exc))
        if reading.in_recovery:
            return self._unread(
                request,
                "primary-is-a-standby",
                f"{settings.host}:{settings.port} answers in recovery, so it is not the primary",
            )
        found = breaches_of(reading, settings)
        store = self._streaks(Path(settings.streak_path))
        previous = store.load()
        counted = {subject: previous.get(subject, 0) + 1 for subject in found}
        if request.write:
            store.save(counted)
        alarms = tuple(
            f"{subject}: {found[subject]}"
            for subject in sorted(found)
            if counted[subject] >= settings.persist_runs
        )
        waiting = tuple(
            f"waiting:{subject}: run {counted[subject]} of {settings.persist_runs}"
            for subject in sorted(found)
            if counted[subject] < settings.persist_runs
        )
        readings = _reading_lines(reading)
        outcome = EnumDbStandbyOutcome.ALARM if alarms else EnumDbStandbyOutcome.OK
        return self._finish(
            request, outcome, alarms, readings, waiting, "; ".join(readings)
        )

    def _unread(
        self, request: ModelDbStandbyCommand, reason: str, detail: str
    ) -> ModelDbStandbyResult:
        return self._finish(
            request,
            EnumDbStandbyOutcome.INDETERMINATE,
            (),
            (),
            (reason,),
            f"the standby was not read, so it is not known to be healthy: {detail}",
        )

    def _finish(
        self,
        request: ModelDbStandbyCommand,
        outcome: EnumDbStandbyOutcome,
        alarms: tuple[str, ...],
        readings: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelDbStandbyResult:
        failure = ""
        if outcome is EnumDbStandbyOutcome.ALARM:
            failure = f"alarm:{CONDITION}"
        elif outcome is EnumDbStandbyOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelDbStandbyResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=alarms,
            readings=readings,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self, request: ModelDbStandbyCommand, result: ModelDbStandbyResult
    ) -> ModelDbStandbyResult:
        """Hand the verdict to the alarm delivery; a probe never delivers, and an OK clears an open episode."""
        if self._delivery is None or not request.write:
            return result
        try:
            typed = []
            for line in result.alarms:
                subject, separator, detail = line.partition(": ")
                if not separator:
                    raise ValueError(
                        f"alarm line {line!r} names no subject before ': '"
                    )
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
        result: ModelDbStandbyResult, entries: tuple[str, ...], failure: str
    ) -> ModelDbStandbyResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelDbStandbyResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "db_standby_run_completed"
        if result.outcome is EnumDbStandbyOutcome.OK
        else "db_standby_run_failed"
    ]
    return [
        (topics["db_standby_run_started"], {"correlation_id": cid}),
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
    "HandlerDbStandby",
    "breaches_of",
    "events_for",
    "load_topics",
]
