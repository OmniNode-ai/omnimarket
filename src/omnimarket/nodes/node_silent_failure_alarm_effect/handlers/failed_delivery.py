# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab alarm delivery's own failed results, one alarm per cause (OMN-26619).

THE INCIDENT. Between 2026-12-16 and 2026-12-23 the delivery member failed 12,859 results and nobody heard: it is the
alarm path, and nothing read what it said about itself. The alarm tick reads those results since the last tick that
could read them, groups the failed ones by cause, and raises each cause once per episode through its own channel
sender, which does not pass through the member. Nothing is delivered again. A topic nobody could read is UNREAD.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from omnimarket.models.silent_failure_alarm.ticket_cell import ticket_cell

from ..models import ModelSilentFailureAlarmOptions
from ..protocols import ProtocolAlarmLedger
from .alarm_io import (
    HEALTHY_TICKS_TO_RESOLVE,
    STAMP_FORMAT,
    count_healthy_tick,
    episode_id,
    one_line,
    open_minutes,
    parse_stamp,
)
from .failed_delivery_reader import read_delivery_results

FAILED_DELIVERY = "failed-delivery"
_LANE = "silent-failure-alarm"
_CATEGORY = "failed_delivery"
# With no reading on record, or after a long unread stretch, how far back a reading goes.
FIRST_LOOKBACK = timedelta(hours=1)
MAX_LOOKBACK = timedelta(hours=24)
_CAUSE_LIMIT = 160
_STEP = re.compile(r"\b(?:channel|ledger-read|ledger|placement-outage): ")
# Values that differ between two failures of one cause.
_VARYING = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)?"
    r"|\b\d{6,}(?:\.\d+)?\b"
)

#: The completed events from a stamp on, as record bodies; raises when the topic could not be read.
DeliveryReader = Callable[[datetime], tuple[bytes, ...]]


@dataclass(frozen=True)
class FailedDeliveryReading:
    """FAILING, CLEAN or UNREAD, the failed results per cause, and why anything was not read."""

    state: str
    since: datetime
    causes: Counter[str] = field(default_factory=Counter)
    problem: str = ""


def episode_name(cause: str) -> str:
    return f"{FAILED_DELIVERY}.{hashlib.sha256(cause.encode()).hexdigest()[:10]}"


def _cause(text: str) -> str:
    """The failure without the subject it happened to: from the step's name on, varying values masked."""
    found = _STEP.search(text)
    tail = text[found.start() :] if found else text
    return _VARYING.sub("#", one_line(tail.replace("|", "/"), "no cause stated"))[
        :_CAUSE_LIMIT
    ]


def _causes(result: dict[str, object]) -> set[str]:
    deliveries = result.get("deliveries")
    stated = [
        str(item["failure"])
        for item in (deliveries if isinstance(deliveries, list) else [])
        if isinstance(item, dict) and item.get("failure")
    ]
    return {_cause(text) for text in stated or [str(result.get("failure") or "")]}


def _result_of(body: bytes) -> dict[str, object] | None:
    """The delivery result of one record, from the envelope's payload or the bare body; None when it is neither."""
    try:
        document = json.loads(body)
    except ValueError:
        return None
    if isinstance(document, dict) and isinstance(document.get("payload"), dict):
        document = document["payload"]
    if isinstance(document, dict) and isinstance(document.get("outcome"), str):
        return document
    return None


def cursor_file(delivery_state_file: Path) -> Path:
    return delivery_state_file.with_name("delivery-results-reading.json")


def read_since_of(path: Path, now: datetime) -> datetime:
    """The stamp of the last tick that read the topic, bounded to the lookbacks."""
    try:
        at = parse_stamp(str(json.loads(path.read_text(encoding="utf-8"))["read_to"]))
    except (OSError, ValueError, KeyError, TypeError):
        at = None
    return now - FIRST_LOOKBACK if at is None else max(at, now - MAX_LOOKBACK)


def write_cursor(path: Path, at: datetime) -> str:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(
            json.dumps({"read_to": at.strftime(STAMP_FORMAT)}) + "\n", encoding="utf-8"
        )
        temporary.replace(path)
    except OSError as exc:
        return one_line(exc, "delivery results reading could not be recorded")
    return ""


def read_failed(reader: DeliveryReader, since: datetime) -> FailedDeliveryReading:
    try:
        bodies = reader(since)
    except (
        Exception
    ) as exc:  # whatever kept the reading away, an unread topic is never zero failures
        return FailedDeliveryReading(
            "UNREAD", since, problem=f"{type(exc).__name__}: {exc}"[:300]
        )
    causes: Counter[str] = Counter()
    unparsed = 0
    for body in bodies:
        result = _result_of(body)
        if result is None:
            unparsed += 1
        elif result["outcome"] == "failed":
            causes.update(_causes(result))
    problem = f"{unparsed} record(s) could not be parsed" if unparsed else ""
    state = "UNREAD" if unparsed else "FAILING" if causes else "CLEAN"
    return FailedDeliveryReading(state, since, causes, problem)


def alarm_texts(
    cause: str, count: int, since: datetime, ticket: str | None
) -> tuple[str, str]:
    """(FRICTION cells, alert text) of one cause."""
    finding = (
        f"the lab alarm delivery failed {count} results since {since.strftime(STAMP_FORMAT)}, "
        f"cause: {cause}"
    )
    fix = "read the delivery member's log; the failed alarms are not sent again"
    cells = (
        f"FRICTION | lane={_LANE} | {ticket_cell(ticket)} | actor=launchd:{_LANE} | class={FAILED_DELIVERY} | "
        f"count={count} | cost=est ~{count} lab alarms not delivered | {finding}; fix: {fix}"
    )
    return cells, f"LAB ALARM DELIVERY FAILED {count} results: {finding}; fix: {fix}"


def raise_failed_deliveries(
    now: datetime,
    apply: bool,
    sends_lab_wide: bool,
    *,
    options: ModelSilentFailureAlarmOptions,
    reader: DeliveryReader | None,
    ledger: ProtocolAlarmLedger,
    deliver: Callable[[str, str], tuple[bool, str, str | None]],
    say_recovered: Callable[
        [str, str, dict[str, object], int, dict[str, dict[str, object]], list[str]],
        None,
    ],
    opened: dict[str, dict[str, object]],
    pending: dict[str, dict[str, object]],
    delivered_log: dict[str, dict[str, object]],
    alarms: list[str],
    rows: list[str],
    raised_now: set[str],
    warnings: list[str],
) -> str:
    """Raise each new cause of a failed lab alarm delivery once, and close the causes that ended (OMN-26619)."""
    declared = options.delivery_results
    if declared is None:
        return "UNCONFIGURED"
    if not sends_lab_wide:
        return "not-sender"
    reader = reader or partial(
        read_delivery_results,
        bus_lane=declared.bus_lane,
        workspace_root=declared.workspace_root,
    )
    cursor = cursor_file(options.delivery_state_file)
    reading = read_failed(reader, read_since_of(cursor, now))
    if reading.problem:
        warnings.append(
            "silent_failure_alarm: the lab alarm delivery results are unread: "
            f"{reading.problem}"
        )
    ticket = options.alarm_class_tickets.get(FAILED_DELIVERY)
    for cause, count in sorted(reading.causes.items()):
        name = episode_name(cause)
        if name in opened:
            opened[name]["healthy_ticks"] = 0
            continue
        cells, alert = alarm_texts(cause, count, reading.since, ticket)
        row = f"{now.strftime(STAMP_FORMAT)} | {cells}"
        alarms.append(name)
        rows.append(row)
        if not apply:
            continue
        appended, detail = ledger.append(row)
        if not appended:
            warnings.append(
                f"silent_failure_alarm: {name} ledger append failed: {detail}"
            )
        opened[name] = {"started": now.strftime(STAMP_FORMAT), "healthy_ticks": 0}
        raised_now.add(name)
        category = f"{_CATEGORY}_alarm"
        delivered, detail, ref = deliver(category, alert)
        if delivered:
            pending.pop(name, None)
            delivered_log[name] = {"at": now.strftime(STAMP_FORMAT), "message_ref": ref}
        else:
            warnings.append(
                f"silent_failure_alarm: {name} alert not delivered: {detail}"
            )
            pending[name] = {
                "category": category,
                "alert": alert,
                "recorded_at": now.strftime(STAMP_FORMAT),
                "attempts": 1,
            }
    # An unread reading says nothing about whether a cause ended.
    if reading.state == "UNREAD":
        return reading.state
    ended = {episode_name(cause) for cause in reading.causes}
    for name in sorted(opened):
        if not name.startswith(f"{FAILED_DELIVERY}.") or name in ended:
            continue
        current = opened[name]
        if count_healthy_tick(current, True) < HEALTHY_TICKS_TO_RESOLVE:
            continue
        minutes = open_minutes(now, current)
        row = (
            f"{now.strftime(STAMP_FORMAT)} | STATUS | lane={_LANE} | {ticket_cell(ticket)} | "
            f"actor=launchd:{_LANE} | episode={episode_id(name, current)} | "
            f"resolved={FAILED_DELIVERY} | open_minutes={minutes} | "
            f"{name} alarm resolved after {minutes} minutes open"
        )
        rows.append(row)
        if not apply:
            continue
        appended, detail = ledger.append(row)
        if appended:
            del opened[name]
            say_recovered(name, _CATEGORY, current, minutes, delivered_log, warnings)
            pending.pop(name, None)
        else:
            warnings.append(
                f"silent_failure_alarm: {name} resolved row append failed: {detail}"
            )
    if apply:
        problem = write_cursor(cursor, now)
        if problem:
            warnings.append(f"silent_failure_alarm: {problem}")
    return reading.state


__all__ = [
    "FAILED_DELIVERY",
    "DeliveryReader",
    "FailedDeliveryReading",
    "alarm_texts",
    "cursor_file",
    "episode_name",
    "raise_failed_deliveries",
    "read_failed",
    "read_since_of",
    "write_cursor",
]
