# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk full stall alarm of the lab hosts (OMN-28174).

The scheduled readback reads each host's stalled-seconds counter from Prometheus and hands what it found to the lab
alarm delivery (node_lab_alarm_deliver_effect), which posts once when an episode begins and once when it ends. The
limit and the hold time are the settings store's. A setting that cannot be read is its own alarm, and so is a host
with no sample for the hold time. A host that cannot be judged neither raises nor ends a stall episode, so it is never
read as healthy.

A host alarms when every scrape interval of the newest hold time was above the limit, and recovers when every one
was at or below it. Each host is a delivery condition of its own, so one host's recovery ends only its episode.
"""

from __future__ import annotations

import json
import urllib.parse
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
    resolve_lane_overlay_store,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.overlay_documents.model_host_io_stall_alarm_overlay import (
    ModelHostIoStallAlarmOverlay,
)

OVERLAY_ID = "host_io_stall_alarm"
STALL_CONDITION = "lab_host_io_stall"
SETTING_CONDITION = "lab_host_io_stall_setting_missing"
UNREAD_CONDITION = "lab_host_io_stall_unread"
METRIC = "node_pressure_io_stalled_seconds_total"

Deliver = Callable[[ModelLabAlarmDeliveryRequest], ModelLabAlarmDeliveryResult]
Samples = Sequence[tuple[float, float]]
#: ``environ`` -> ``((limit_percent, hold_seconds), "")``, else ``(None, why)``.
SettingsReader = Callable[[Mapping[str, str]], tuple[tuple[float, int] | None, str]]


@dataclass
class IoStallReport:
    """What one run read and could not deliver."""

    lines: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)


def no_delivery(
    request: ModelLabAlarmDeliveryRequest,
) -> ModelLabAlarmDeliveryResult:
    """The default of a caller that wired no delivery: it refuses, so an unsent alarm fails the run."""
    raise OSError(f"no alarm delivery is wired for {request.condition}")


def load_stall_settings(
    environ: Mapping[str, str], store: ProtocolOverlayStore | None = None
) -> tuple[tuple[float, int] | None, str]:
    """``((limit_percent, hold_seconds), "")``, else ``(None, why)``."""
    try:
        chosen = store if store is not None else resolve_declared_overlay_store(environ)
        if chosen is None:
            # A host with no store inputs reads the lane's settings snapshot, on the bus the process declares.
            lane = resolve_lane_overlay_store(environ)
            chosen = None if lane is None else lane.store
        document = load_store_setting(
            OVERLAY_ID,
            ModelHostIoStallAlarmOverlay,
            environ,
            store=chosen,
            default=ModelHostIoStallAlarmOverlay(),
        )
    except Exception as exc:  # any failure to read is one fact: the setting is unknown
        return None, f"the settings store could not be read ({type(exc).__name__})"
    if document.limit_percent is None or document.hold_seconds is None:
        missing = [
            name
            for name in ("limit_percent", "hold_seconds")
            if getattr(document, name) is None
        ]
        return (
            None,
            f"the settings store holds no {OVERLAY_ID} {' and '.join(missing)}",
        )
    return (float(document.limit_percent), document.hold_seconds), ""


def parse_range_matrix(text: str) -> dict[str, list[tuple[float, float]]]:
    """A Prometheus range answer as host -> (time, value) samples in time order; ValueError when it is not one."""
    answer = json.loads(text)
    try:
        if answer["status"] != "success" or answer["data"]["resultType"] != "matrix":
            raise ValueError("not a successful range answer")
        return {
            series["metric"]["host"]: sorted(
                (float(at), float(value)) for at, value in series["values"]
            )
            for series in answer["data"]["result"]
            if "host" in series["metric"]
        }
    except (KeyError, TypeError) as exc:
        raise ValueError(f"not a range answer ({type(exc).__name__})") from None


def judge(
    samples: Samples,
    *,
    now: float,
    limit_percent: float,
    hold_seconds: int,
    max_age_seconds: int,
) -> tuple[EnumDeliveryCondition, float | None, float | None]:
    """``(verdict, newest percent, lowest percent)`` over the newest hold time of a stalled-seconds counter."""
    unknown = (EnumDeliveryCondition.INDETERMINATE, None, None)
    if len(samples) < 2 or now - samples[-1][0] > max_age_seconds:
        return unknown
    percents: list[float] = []
    for (older_at, older), (newer_at, newer) in zip(
        reversed(samples[:-1]), reversed(samples[1:]), strict=True
    ):
        if newer_at <= older_at or newer < older:  # a restarted counter proves nothing
            return unknown
        percents.append(100.0 * (newer - older) / (newer_at - older_at))
        if samples[-1][0] - older_at >= hold_seconds:
            break
    else:
        return unknown  # the samples cover less than the hold time
    if all(percent > limit_percent for percent in percents):
        verdict = EnumDeliveryCondition.ALARM
    elif all(percent <= limit_percent for percent in percents):
        verdict = EnumDeliveryCondition.OK
    else:
        verdict = EnumDeliveryCondition.INDETERMINATE
    return verdict, percents[0], min(percents)


def unread(
    samples: Samples, *, now: float, hold_seconds: int, max_age_seconds: int
) -> EnumDeliveryCondition:
    """ALARM after a whole hold time without a sample, OK on a fresh one, else INDETERMINATE."""
    age = now - samples[-1][0] if samples else None
    if age is None or age > hold_seconds:
        return EnumDeliveryCondition.ALARM
    if age <= max_age_seconds:
        return EnumDeliveryCondition.OK
    return EnumDeliveryCondition.INDETERMINATE


def _send(
    deliver: Deliver,
    report: IoStallReport,
    condition: str,
    subject: str,
    outcome: EnumDeliveryCondition,
    detail: str,
) -> None:
    alarm = outcome is EnumDeliveryCondition.ALARM
    try:
        result = deliver(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid.uuid4()),
                condition=condition,
                outcome=outcome,
                alarms=(
                    (
                        ModelLabAlarm(
                            condition=condition, subject=subject, detail=detail
                        ),
                    )
                    if alarm
                    else ()
                ),
                evidence=detail,
                recovery_detail="" if alarm else detail,
            )
        )
    except Exception as exc:  # an alarm that could not be handed over fails the run
        report.failures.append(f"{condition}: {type(exc).__name__}")
        return
    if result.outcome is EnumDeliveryOutcome.FAILED:
        report.failures.append(f"{condition}: {result.failure}")


def run_io_stall(
    hosts: Sequence[str],
    *,
    query_url: str,
    job: str,
    scrape_interval_seconds: int,
    max_age_seconds: int,
    get: Callable[[str], str],
    now: float,
    environ: Mapping[str, str],
    read_settings: SettingsReader,
    deliver: Deliver,
) -> IoStallReport:
    """Read, judge and deliver every host's stall; without the settings, deliver the setting's own alarm."""
    report = IoStallReport()
    settings, problem = read_settings(environ)
    if settings is None:
        report.lines.append(f"IO STALL not judged: {problem}")
        _send(
            deliver,
            report,
            SETTING_CONDITION,
            OVERLAY_ID,
            EnumDeliveryCondition.ALARM,
            f"disk full stall is not watched on any lab host: {problem}",
        )
        return report
    limit, hold = settings
    _send(
        deliver,
        report,
        SETTING_CONDITION,
        OVERLAY_ID,
        EnumDeliveryCondition.OK,
        "the disk full stall settings are read again",
    )
    # Long enough that the oldest sample is at least the hold time before the newest one that still counts.
    window = hold + max_age_seconds + scrape_interval_seconds
    query = f'{METRIC}{{job="{job}"}}[{window}s]'
    try:
        series = parse_range_matrix(
            get(f"{query_url}?{urllib.parse.urlencode({'query': query})}")
        )
    except (OSError, ValueError) as exc:
        report.lines.append(f"IO STALL unread ({type(exc).__name__})")
        return report
    for host in hosts:
        reading = unread(
            series.get(host, []),
            now=now,
            hold_seconds=hold,
            max_age_seconds=max_age_seconds,
        )
        if reading is not EnumDeliveryCondition.INDETERMINATE:
            missing = reading is EnumDeliveryCondition.ALARM
            _send(
                deliver,
                report,
                f"{UNREAD_CONDITION}.{host}",
                host,
                reading,
                f"{host}: no stall reading for {hold}s, so its disk stall is not watched"
                if missing
                else f"{host}: its stall reading is back",
            )
        verdict, latest, lowest = judge(
            series.get(host, []),
            now=now,
            limit_percent=limit,
            hold_seconds=hold,
            max_age_seconds=max_age_seconds,
        )
        if latest is None:
            report.lines.append(f"IO STALL {host} unread")
            continue
        report.lines.append(f"IO STALL {host} {verdict.value} now={latest:.0f}%")
        if verdict is EnumDeliveryCondition.INDETERMINATE:
            continue
        above = verdict is EnumDeliveryCondition.ALARM
        _send(
            deliver,
            report,
            f"{STALL_CONDITION}.{host}",
            host,
            verdict,
            f"{host}: disk full IO stall {'above' if above else 'at or below'} {limit:g}% for {hold}s; "
            f"now {latest:.0f}%, lowest in that time {lowest:.0f}%",
        )
    return report


__all__ = [
    "OVERLAY_ID",
    "IoStallReport",
    "judge",
    "load_stall_settings",
    "no_delivery",
    "parse_range_matrix",
    "run_io_stall",
    "unread",
]
