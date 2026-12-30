# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The probe-failed-twice condition: a scheduled probe whose newest verdicts are all failures (OMN-28605).

The verdicts are the board probe result rows the projection API serves, one row per execution, so the count and
its reset are read from that history and no state of this node's own is kept: the newest
``consecutive_failures`` judged rows of one check and tenant must all be FAIL, and one PASS among them raises none.
An INDETERMINATE row is neither and is passed over. The delivery posts once per episode; a PASS ends it.

The exposure pages oldest first by cursor, so the source walks it to its end before anything is judged. A tenant
whose newest verdict is ``stale_after_seconds`` or more behind the newest of its check is no longer probed and is
not judged.

A history that cannot answer (unreadable, longer than ``max_pages``, or no verdict of a watched check) is
INDETERMINATE, never OK: an OK would end an episode nothing showed had ended.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import timedelta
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
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_probe_failed_twice import (
    EnumProbeFailedTwiceOutcome,
    ModelProbeFailedTwiceCommand,
    ModelProbeFailedTwiceResult,
    ModelProbeFailedTwiceRules,
    ModelProbeVerdictPage,
    ModelProbeVerdictRow,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProbeVerdictsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolProbeVerdictSource,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "probe_failed_twice"


def load_rules(path: Traversable = CONTRACT) -> ModelProbeFailedTwiceRules:
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelProbeFailedTwiceRules.model_validate(contract["probe_failed_twice"])


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def load_verdict_exposure(path: Traversable = CONTRACT) -> str:
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return str(contract["probe_verdict_reading"]["exposure"])


def events_for(
    result: ModelProbeFailedTwiceResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    role = (
        "probe_failed_twice_run_failed"
        if result.outcome is EnumProbeFailedTwiceOutcome.INDETERMINATE
        else "probe_failed_twice_run_completed"
    )
    return [(topics[role], result.model_dump(mode="json"))]


class HttpProbeVerdictSource:
    """``GET /projection/{exposure}``, following ``next_cursor`` until the last page."""

    def __init__(
        self,
        *,
        url_reader: Callable[[], str],
        exposure: str,
        timeout_seconds: float,
        max_pages: int,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url_reader = url_reader
        self._exposure = exposure
        self._timeout_seconds = timeout_seconds
        self._max_pages = max_pages
        self._transport = transport

    def read(self) -> ModelProbeVerdictPage:
        try:
            url = self._url_reader()
        except Exception as exc:  # any settings failure is one fact: no address
            raise ProbeVerdictsUnreadableError(
                f"projection-address-unread:{type(exc).__name__}"
            ) from None
        try:
            with httpx.Client(
                base_url=url,
                timeout=self._timeout_seconds,
                transport=self._transport,
            ) as client:
                return ModelProbeVerdictPage(rows=self._walk(client))
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            ValidationError,
        ) as exc:
            raise ProbeVerdictsUnreadableError(
                f"projection-read-failed:{type(exc).__name__}"
            ) from None

    def _walk(self, client: httpx.Client) -> tuple[ModelProbeVerdictRow, ...]:
        # A row written again during the walk is served twice; the dict keeps one.
        rows: dict[ModelProbeVerdictRow, None] = {}
        cursor: str | None = None
        for _ in range(self._max_pages):
            response = client.get(
                f"/projection/{self._exposure}",
                params={} if cursor is None else {"since": cursor},
            )
            if response.status_code != 200:
                raise ProbeVerdictsUnreadableError(
                    f"projection-read-http-{response.status_code}"
                )
            body = response.json()
            rows.update(
                dict.fromkeys(
                    ModelProbeVerdictRow.model_validate(row) for row in body["rows"]
                )
            )
            if not body["truncated"]:
                return tuple(rows)
            if body["next_cursor"] is None or body["next_cursor"] == cursor:
                raise ProbeVerdictsUnreadableError("projection-walk-stalled")
            cursor = str(body["next_cursor"])
        raise ProbeVerdictsUnreadableError("projection-walk-page-cap")


def _evidence(row: ModelProbeVerdictRow, name: str) -> str:
    prefix = f"{name}="
    return next(
        (item[len(prefix) :] for item in row.evidence_items if item.startswith(prefix)),
        "",
    )


class HandlerProbeFailedTwice:
    """Read the newest verdicts; a probe whose last judged ones all failed alarms."""

    def __init__(
        self,
        *,
        rules: ModelProbeFailedTwiceRules,
        source: ProtocolProbeVerdictSource,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._rules = rules
        self._source = source
        self._delivery = delivery

    def handle(
        self, request: ModelProbeFailedTwiceCommand
    ) -> ModelProbeFailedTwiceResult:
        try:
            page = self._source.read()
        except ProbeVerdictsUnreadableError as exc:
            return ModelProbeFailedTwiceResult(
                correlation_id=request.correlation_id,
                outcome=EnumProbeFailedTwiceOutcome.INDETERMINATE,
                reasons=(str(exc),),
            )
        alarms, recovered, undecided = self._judge(page)
        if alarms:
            outcome = EnumProbeFailedTwiceOutcome.ALARM
        elif undecided:
            outcome = EnumProbeFailedTwiceOutcome.INDETERMINATE
        else:
            outcome = EnumProbeFailedTwiceOutcome.OK
        delivered, failure = self._deliver(request, outcome, alarms, recovered)
        return ModelProbeFailedTwiceResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(f"{a.subject}: {a.detail}" for a in alarms),
            reasons=undecided,
            delivery=delivered,
            failure=failure,
        )

    def _judge(
        self, page: ModelProbeVerdictPage
    ) -> tuple[tuple[ModelLabAlarm, ...], tuple[str, ...], tuple[str, ...]]:
        bound = self._rules.consecutive_failures
        alarms: list[ModelLabAlarm] = []
        recovered: list[str] = []
        undecided: list[str] = []
        for check_id in self._rules.check_ids:
            by_tenant: dict[str, list[ModelProbeVerdictRow]] = {}
            for row in sorted(page.rows, key=lambda r: r.finished_at, reverse=True):
                if row.check_id == check_id and row.outcome != "INDETERMINATE":
                    tenant = _evidence(row, "tenant_id") or "unknown"
                    by_tenant.setdefault(tenant, []).append(row)
            if not by_tenant:
                undecided.append(f"no-verdicts:{check_id}")
                continue
            stale_before = max(
                rows[0].finished_at for rows in by_tenant.values()
            ) - timedelta(seconds=self._rules.stale_after_seconds)
            for tenant, rows in by_tenant.items():
                if rows[0].finished_at <= stale_before:
                    continue
                subject = f"{check_id}:{tenant}"
                newest = rows[:bound]
                if any(row.outcome == "PASS" for row in newest):
                    if newest[0].outcome == "PASS":
                        recovered.append(subject)
                    continue
                if len(newest) < bound:
                    continue
                latest = newest[0]
                reason = ",".join(latest.reasons)
                detail = _evidence(latest, "failure_reason")
                alarms.append(
                    ModelLabAlarm(
                        condition=CONDITION,
                        subject=subject,
                        detail=(
                            f"check {check_id} failed {bound} times in a row for tenant {tenant}; "
                            f"reason: {reason}{f' ({detail})' if detail else ''}; "
                            f"newest verdict {latest.finished_at.isoformat()}"
                        ),
                    )
                )
        return tuple(alarms), tuple(recovered), tuple(undecided)

    def _deliver(
        self,
        request: ModelProbeFailedTwiceCommand,
        outcome: EnumProbeFailedTwiceOutcome,
        alarms: tuple[ModelLabAlarm, ...],
        recovered: tuple[str, ...],
    ) -> tuple[tuple[str, ...], str]:
        if self._delivery is None or not request.write:
            return (), ""
        result = self._delivery.handle(
            ModelLabAlarmDeliveryRequest(
                correlation_id=request.correlation_id,
                condition=CONDITION,
                outcome=EnumDeliveryCondition(outcome.value),
                alarms=alarms,
                cleared_subjects=recovered
                if outcome is EnumProbeFailedTwiceOutcome.ALARM
                else (),
                evidence="; ".join(a.detail for a in alarms),
            )
        )
        lines = tuple(delivery.line() for delivery in result.deliveries)
        if result.outcome is EnumDeliveryOutcome.FAILED:
            return lines, f"delivery-failed: {result.failure}"
        return lines, ""


__all__: list[str] = [
    "CONDITION",
    "HandlerProbeFailedTwice",
    "HttpProbeVerdictSource",
    "events_for",
    "load_rules",
    "load_topics",
    "load_verdict_exposure",
]
