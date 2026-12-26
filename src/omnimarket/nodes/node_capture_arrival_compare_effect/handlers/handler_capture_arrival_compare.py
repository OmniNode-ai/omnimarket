# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare published transcript counts against arrived events (OMN-28246)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.load_settings import (
    alarm_command_topic,
    load_settings,
    window_length,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.handlers.postgres_arrived_reader import (
    open_arrived_reader,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.models import (
    EnumArrivalStatus,
    ModelArrivalRow,
    ModelArrivedCount,
    ModelCaptureArrivalCompareRequest,
    ModelCaptureArrivalCompareResult,
    ModelCaptureArrivalSettings,
    ModelHostTranscriptCount,
)
from omnimarket.nodes.node_capture_arrival_compare_effect.protocols import (
    ProtocolArrivedReader,
)

logger = logging.getLogger(__name__)

_CONDITION = "capture_arrival_gap"


class HandlerCaptureArrivalCompare:
    """Compare published transcript counts against arrived events for one hour."""

    def __init__(
        self,
        *,
        event_publisher: Callable[[str, bytes], object] | None = None,
        reader_factory: Callable[[], ProtocolArrivedReader] = open_arrived_reader,
        settings_loader: Callable[[], ModelCaptureArrivalSettings] = load_settings,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        # The reader and the store are opened per request, never while the runtime wires the node.
        self._publish = event_publisher
        self._reader_factory = reader_factory
        self._load_settings = settings_loader
        self._clock = clock or (lambda: datetime.now(UTC))

    def handle(
        self, request: ModelCaptureArrivalCompareRequest
    ) -> ModelCaptureArrivalCompareResult:
        correlation_id = request.correlation_id

        # Determine window
        if request.window_end is not None:
            window_end = request.window_end
        else:
            now = self._clock().astimezone(UTC)
            window_end = now.replace(minute=0, second=0, microsecond=0)
        window_start = window_end - window_length()

        failures: list[str] = []

        # The store is read on every request: a value set there holds from the next run.
        try:
            settings = self._load_settings()
        except Exception as exc:
            logger.error("capture arrival settings unreadable: %s", exc)
            settings = ModelCaptureArrivalSettings()
            failures.append(f"settings store unreadable: {type(exc).__name__}")
        if settings.allowed_gap is None:
            failures.append("allowed_gap is not set in the settings store")
        if not settings.expected_hosts:
            failures.append("expected_hosts is not set in the settings store")

        # Filter published counts to matching window (case-insensitive host match)
        usable: dict[str, ModelHostTranscriptCount] = {}
        for pub in request.published:
            if pub.window_start == window_start and pub.window_end == window_end:
                usable[pub.host.lower()] = pub

        # Every expected host needs a count: a missing one is a failure, never a zero gap
        for host in settings.expected_hosts or ():
            if host.lower() not in usable:
                failures.append(f"no published count for host {host}")

        # Read arrived counts
        arrived_rows: tuple[ModelArrivedCount, ...] = ()
        readable = True
        try:
            reader = self._reader_factory()
            arrived_rows = tuple(reader.read(window_start, window_end))
        except Exception as exc:
            logger.error("events table unreadable: %s", exc)
            readable = False
            failures.append(f"events table unreadable: {type(exc).__name__}")

        # Build lookup: (host_lower, source) -> ModelArrivedCount
        arrived_map: dict[tuple[str, str], ModelArrivedCount] = {}
        for a in arrived_rows:
            arrived_map[(a.host.lower(), a.source)] = a

        # Build rows: one per (host, source) of every usable count
        rows: list[ModelArrivalRow] = []
        for host_lower, pub in usable.items() if readable else ():
            published_sources = {s.source for s in pub.sources}
            # Published sources
            for src in pub.sources:
                key = (host_lower, src.source)
                arrived = arrived_map.get(key)
                arrived_tc = arrived.tool_calls if arrived else 0
                arrived_pr = arrived.prompts if arrived else 0
                rows.append(
                    ModelArrivalRow(
                        host=pub.host,
                        source=src.source,
                        sent_tool_calls=src.tool_calls,
                        arrived_tool_calls=arrived_tc,
                        gap_tool_calls=src.tool_calls - arrived_tc,
                        sent_prompts=src.prompts,
                        arrived_prompts=arrived_pr,
                        gap_prompts=src.prompts - arrived_pr,
                    )
                )
            # Arrived sources not published by this host get a row with sent 0
            for (a_host, a_source), a in arrived_map.items():
                if a_host == host_lower and a_source not in published_sources:
                    rows.append(
                        ModelArrivalRow(
                            host=pub.host,
                            source=a_source,
                            sent_tool_calls=0,
                            arrived_tool_calls=a.tool_calls,
                            gap_tool_calls=-a.tool_calls,
                            sent_prompts=0,
                            arrived_prompts=a.prompts,
                            gap_prompts=-a.prompts,
                        )
                    )

        # A gap over the limit alarms per host and source; so does every failure
        allowed_gap = settings.allowed_gap
        gaps = [
            ModelLabAlarm(
                condition=_CONDITION,
                subject=f"{row.host}/{row.source}",
                detail=(
                    f"gap tool_calls={row.gap_tool_calls}, prompts={row.gap_prompts} "
                    f"exceeds allowed_gap={allowed_gap}"
                ),
            )
            for row in rows
            if allowed_gap is not None
            and max(row.gap_tool_calls, row.gap_prompts) > allowed_gap
        ]
        alarms = gaps + [
            ModelLabAlarm(condition=_CONDITION, subject=failure, detail=failure)
            for failure in failures
        ]
        status = (
            EnumArrivalStatus.FAILED
            if failures
            else EnumArrivalStatus.GAP
            if gaps
            else EnumArrivalStatus.OK
        )
        evidence = "; ".join(
            f"host={r.host} source={r.source} sent={r.sent_tool_calls} "
            f"arrived={r.arrived_tool_calls} gap={r.gap_tool_calls}"
            for r in rows
        )
        published_alarm = self._deliver(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(correlation_id),
                condition=_CONDITION,
                outcome=EnumDeliveryCondition.ALARM
                if alarms
                else EnumDeliveryCondition.OK,
                alarms=tuple(alarms),
                evidence=evidence or "no rows compared",
            )
        )

        return ModelCaptureArrivalCompareResult(
            correlation_id=correlation_id,
            status=status,
            window_start=window_start,
            window_end=window_end,
            rows=tuple(rows),
            failures=tuple(failures),
            alarms=tuple(alarm.subject for alarm in alarms),
            alarm_published=published_alarm,
        )

    def _deliver(self, request: ModelLabAlarmDeliveryRequest) -> bool:
        """Publish the alarm delivery command; False when this caller has no bus."""
        publish = self._publish
        if publish is None:
            return False
        publish(alarm_command_topic(), request.model_dump_json().encode())
        return True


__all__ = ["HandlerCaptureArrivalCompare"]
