# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The k3s-datastore condition: the lab cluster's database stopped compacting, or grew past its size (OMN-28167).

The server removes old revisions every five minutes. On 2026-12-18 one removal ran past its time limit, a defect of the
server's version then switched the removal off without another log line, and the file grew for five days with nothing to
say so. Two subjects, both against limits the overlay declares:

``<unit>/compaction``: the newest journal line in which the compact revision moved forward is older than
``max_compaction_age_seconds``, or the journal window holds none although the unit logged something.
``<unit>/database-size``: the database file is larger than ``max_database_bytes``.

A breach alarms even when the other side cannot be read. With no breach, a side that cannot be read is INDETERMINATE,
never OK.
"""

from __future__ import annotations

import re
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
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_k3s_datastore import (
    EnumK3sDatastoreOutcome,
    ModelK3sDatastoreCommand,
    ModelK3sDatastoreResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelK3sDatastoreSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    K3sDatastoreUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolK3sDatastoreReader,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "k3s_datastore"

_DETAIL_LIMIT: int = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))[
    "k3s_datastore_bounds"
]["detail_limit"]
_PASS = re.compile(r"COMPACT compacted from (\d+) to (\d+)")
#: One committed batch. The pass line above is logged only when a whole pass ends, which a catch-up takes long over.
_BATCH = re.compile(
    r"COMPACT deleted \d+ rows from (\d+) revisions in \S+ - compacted to (\d+)"
)
#: The same round on a server whose datastore is its own etcd (JSON). Every start repeats the last one.
_ETCD = re.compile(r'"finished scheduled compaction","compact-revision":(\d+)')
_FAILED = re.compile(r'Compact failed: ([^"]*)')
_TIME = re.compile(r'(?:time=|"ts":)"([^"]+)"')


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _stamp(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"


def _line_time(line: str) -> datetime:
    found = _TIME.search(line)
    try:
        parsed = datetime.fromisoformat(found.group(1)) if found else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        raise K3sDatastoreUnreadableError("a compaction line carries no readable time")
    return parsed


def _moved_to(line: str) -> int | None:
    """The compact revision a success line reached, or None for a line that advanced nothing."""
    ended = _PASS.search(line)
    if ended and int(ended.group(2)) > int(ended.group(1)):
        return int(ended.group(2))
    batch = _BATCH.search(line)
    if batch and int(batch.group(1)) > 0:
        return int(batch.group(2))
    return None


def _compaction_lines(
    journal: str,
) -> tuple[tuple[datetime, int] | None, tuple[datetime, str] | None]:
    """The newest success that moved the compact revision (with the revision) and the newest failure."""
    success: tuple[datetime, int] | None = None
    failure: tuple[datetime, str] | None = None
    etcd_reached = 0
    for line in journal.splitlines():
        reached = _moved_to(line)
        etcd = _ETCD.search(line)
        if etcd and int(etcd.group(1)) > etcd_reached:
            reached = etcd_reached = int(etcd.group(1))
        if reached is not None:
            at = _line_time(line)
            if success is None or at > success[0]:
                success = (at, reached)
        failed = _FAILED.search(line)
        if failed:
            at = _line_time(line)
            if failure is None or at > failure[0]:
                failure = (at, failed.group(1))
    return success, failure


class HandlerK3sDatastore:
    """Read the server's compaction lines and database size; either limit breached alarms."""

    def __init__(
        self,
        *,
        settings: ModelK3sDatastoreSettings,
        reader: ProtocolK3sDatastoreReader,
        clock: Callable[[], datetime],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._clock = clock
        self._delivery = delivery

    def handle(self, request: ModelK3sDatastoreCommand) -> ModelK3sDatastoreResult:
        breaches: dict[str, str] = {}
        unreadable: dict[str, str] = {}
        readings: list[str] = []
        last: datetime | None = None
        age: int | None = None
        size: int | None = None
        try:
            last, age = self._compaction(breaches, readings)
        except K3sDatastoreUnreadableError as exc:
            unreadable["compaction"] = str(exc)
        try:
            size = self._reader.read_database_bytes(self._settings.timeout_seconds)
        except K3sDatastoreUnreadableError as exc:
            unreadable["database-size"] = str(exc)
        else:
            reading = f"database file {size} bytes (limit {self._settings.max_database_bytes})"
            readings.append(reading)
            if size > self._settings.max_database_bytes:
                breaches["database-size"] = reading
        evidence = "; ".join(readings) or "nothing read"
        if unreadable:
            evidence += "; UNREADABLE: " + "; ".join(
                f"{side} ({why})" for side, why in unreadable.items()
            )
        if breaches:
            outcome = EnumK3sDatastoreOutcome.ALARM
            reasons = tuple(f"{self._settings.unit}/{side}" for side in breaches)
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif unreadable:
            outcome = EnumK3sDatastoreOutcome.INDETERMINATE
            reasons = tuple(f"unreadable:{side}" for side in unreadable)
            failure = "indeterminate:" + ";".join(reasons)
        else:
            outcome = EnumK3sDatastoreOutcome.OK
            reasons = ()
            failure = ""
        result = ModelK3sDatastoreResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(
                f"{self._settings.unit}/{side}: {detail[:_DETAIL_LIMIT]}"
                for side, detail in breaches.items()
            ),
            reasons=reasons,
            evidence=evidence,
            last_compaction_at=last,
            compaction_age_seconds=age,
            database_bytes=size,
            failure=failure,
        )
        return self._deliver(request, result)

    def _compaction(
        self, breaches: dict[str, str], readings: list[str]
    ) -> tuple[datetime | None, int | None]:
        window = self._settings.journal_window_seconds
        limit = self._settings.max_compaction_age_seconds
        timeout = self._settings.timeout_seconds
        success, failed = _compaction_lines(
            self._reader.read_compaction_journal(window, timeout)
        )
        newest_failure = (
            f"; newest failure {_stamp(failed[0])}: {failed[1]}" if failed else ""
        )
        if success is None:
            if not self._reader.unit_logged(window, timeout):
                raise K3sDatastoreUnreadableError(
                    f"{self._settings.unit} logged nothing in the last {window:g}s"
                )
            reading = (
                f"no successful compaction in the last {window:g}s "
                f"(limit {limit:g}s){newest_failure}"
            )
            readings.append(reading)
            breaches["compaction"] = reading
            return None, None
        at, revision = success
        age = int((self._clock() - at).total_seconds())
        reading = (
            f"last successful compaction {_stamp(at)} to revision {revision}, "
            f"{age}s ago (limit {limit:g}s)"
        )
        if age > limit:
            reading += newest_failure
            breaches["compaction"] = reading
        readings.append(reading)
        return at, age

    def _deliver(
        self, request: ModelK3sDatastoreCommand, result: ModelK3sDatastoreResult
    ) -> ModelK3sDatastoreResult:
        """Hand the verdict to the alarm delivery; a probe never delivers. An OK ends an episode."""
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
        result: ModelK3sDatastoreResult, entries: tuple[str, ...], failure: str
    ) -> ModelK3sDatastoreResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelK3sDatastoreResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "k3s_datastore_run_completed"
        if result.outcome is EnumK3sDatastoreOutcome.OK
        else "k3s_datastore_run_failed"
    ]
    return [
        (topics["k3s_datastore_run_started"], {"correlation_id": cid}),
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
    "HandlerK3sDatastore",
    "events_for",
    "load_topics",
]
