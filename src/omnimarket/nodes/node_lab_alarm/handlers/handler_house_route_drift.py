# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The house-route-drift condition: a house routing row must name what the ladder declares and the server serves.

A house row of the routing overlay table replaces the delegation ladder's route for its task type, so a row that is
left behind when a model server moves sends that task type to an address that no longer serves its model. That
happened on 2026-12-19 and delegation failed for four days with nothing alarming (OMN-23906). ALARM names every route
whose address the ladder does not hold, whose model the ladder does not declare there, or whose model the address does
not serve. INDETERMINATE when the rows, the ladder or a served-model list cannot be read and nothing else alarms: an
unreadable source never reads as healthy.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from importlib.resources import files

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_house_route_drift import (
    EnumHouseRouteDriftOutcome,
    ModelHouseRoute,
    ModelHouseRouteDriftCommand,
    ModelHouseRouteDriftResult,
    ModelLadderRung,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    HouseRouteRowsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolHouseRouteRowReader,
    ProtocolRouteLadderReader,
    ProtocolServedModelReader,
    RouteLadderUnreadableError,
    ServedModelsUnreadableError,
)

CONDITION = "house_route_drift"
_BOUNDS = yaml.safe_load(
    (files("omnimarket.nodes.node_lab_alarm") / "contract.yaml").read_text(
        encoding="utf-8"
    )
)["house_route_bounds"]
_DETAIL_LIMIT: int = _BOUNDS["alarm_detail_chars"]


def _base_address(url: str) -> str:
    """The address a chat URL is served from, where ``/models`` also answers."""
    address = url.rstrip("/")
    if address.endswith("/chat/completions"):
        address = address[: -len("/chat/completions")]
    elif address.endswith("/messages"):
        address = address[: -len("/messages")]
    return address.rstrip("/")


def reconcile_house_routes(
    rows: Sequence[ModelHouseRoute],
    ladder: Sequence[ModelLadderRung],
    served: Callable[[str], tuple[str, ...]],
) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    """``(alarms as (subject, detail), one reading per route, routes whose served list was not read)``."""
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for row in rows:
        key = (row.backend_id, _base_address(row.endpoint_url), row.model_name)
        grouped.setdefault(key, []).append(row.task_type)

    ladder_bases: list[tuple[str, ModelLadderRung]] = [
        (_base_address(rung.endpoint_url), rung) for rung in ladder
    ]

    alarms: list[tuple[str, str]] = []
    readings: list[str] = []
    unread: list[str] = []
    cache: dict[str, tuple[str, ...] | ServedModelsUnreadableError] = {}

    for key in sorted(grouped):
        backend_id, address, model_name = key
        task_types = sorted(grouped[key])
        subject = f"{backend_id}@{urllib.parse.urlsplit(address).netloc}"
        holders = [rung for base, rung in ladder_bases if base == address]

        reasons: list[str] = []
        if not holders:
            reasons.append("the ladder holds no rung at this address")
        elif model_name not in {holder.model_name for holder in holders}:
            reasons.append(
                f"the ladder declares {', '.join(sorted({holder.model_name for holder in holders}))} there"
            )

        read_failed = False
        if any(holder.probe for holder in holders) or (
            not holders and address.startswith("http://")
        ):
            if address not in cache:
                try:
                    cache[address] = served(address)
                except ServedModelsUnreadableError as exc:
                    cache[address] = exc
            cached = cache[address]
            if isinstance(cached, ServedModelsUnreadableError):
                read_failed = True
                unread.append(f"{subject} ({cached})")
            elif model_name not in cached:
                reasons.append(f"the address serves {', '.join(cached)}")

        what = f"model {model_name} for {','.join(task_types)}"
        if reasons:
            alarms.append((subject, f"{what}: {'; '.join(reasons)}"))
            readings.append(f"{subject} {what}: {'; '.join(reasons)}")
        elif read_failed:
            readings.append(f"{subject} {what}: not read")
        else:
            readings.append(f"{subject} {what}: agrees")

    return (alarms, readings, unread)


class HandlerHouseRouteDrift:
    """Read the house rows and the ladder, ask each local server what it serves, and alarm on a row that disagrees."""

    def __init__(
        self,
        *,
        rows: ProtocolHouseRouteRowReader,
        ladder: ProtocolRouteLadderReader,
        served: ProtocolServedModelReader,
        delivery: ProtocolAlarmDelivery | None,
        probe_timeout_seconds: float,
    ) -> None:
        self._rows = rows
        self._ladder = ladder
        self._served = served
        self._delivery = delivery
        self._probe_timeout = probe_timeout_seconds

    def handle(
        self, request: ModelHouseRouteDriftCommand
    ) -> ModelHouseRouteDriftResult:
        try:
            rows = self._rows.read()
            ladder = self._ladder.read()
        except (HouseRouteRowsUnreadableError, RouteLadderUnreadableError) as exc:
            return self._finish(
                request,
                EnumHouseRouteDriftOutcome.INDETERMINATE,
                reasons=(f"unreadable:{type(exc).__name__}",),
                evidence=f"UNREADABLE: {exc}",
            )
        if not any(rung.probe for rung in ladder):
            # A ladder read that lost its local endpoints would call every lab row drifted.
            return self._finish(
                request,
                EnumHouseRouteDriftOutcome.INDETERMINATE,
                reasons=("unreadable:ladder",),
                evidence="UNREADABLE: the ladder read holds no local rung",
            )
        alarms, readings, unread = reconcile_house_routes(
            rows,
            ladder,
            lambda address: self._served.read(address, self._probe_timeout),
        )
        evidence = f"{len(rows)} house row(s) read against {len(ladder)} ladder rung(s)"
        if unread:
            evidence = f"{evidence}; UNREADABLE: {'; '.join(unread)}"
        if alarms:
            return self._finish(
                request,
                EnumHouseRouteDriftOutcome.ALARM,
                alarms=tuple(
                    f"{subject}: {detail[:_DETAIL_LIMIT]}" for subject, detail in alarms
                ),
                readings=tuple(readings),
                reasons=tuple(subject for subject, _ in alarms),
                evidence=evidence,
            )
        if unread:
            return self._finish(
                request,
                EnumHouseRouteDriftOutcome.INDETERMINATE,
                readings=tuple(readings),
                reasons=tuple(
                    f"unreadable:{line.partition(' (')[0]}" for line in unread
                ),
                evidence=evidence,
            )
        return self._finish(
            request,
            EnumHouseRouteDriftOutcome.OK,
            readings=tuple(readings),
            evidence=evidence,
        )

    def _finish(
        self,
        request: ModelHouseRouteDriftCommand,
        outcome: EnumHouseRouteDriftOutcome,
        *,
        evidence: str,
        alarms: tuple[str, ...] = (),
        readings: tuple[str, ...] = (),
        reasons: tuple[str, ...] = (),
    ) -> ModelHouseRouteDriftResult:
        failure = ""
        if outcome is EnumHouseRouteDriftOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumHouseRouteDriftOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelHouseRouteDriftResult(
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
        self, request: ModelHouseRouteDriftCommand, result: ModelHouseRouteDriftResult
    ) -> ModelHouseRouteDriftResult:
        """Hand the verdict to the alarm delivery; a probe never delivers.

        An OK is handed over too: it is what clears an episode an alarm opened. A delivery that fails or cannot run is
        named in the result's failure, so the run ends as an alarm meanwhile.
        """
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
        result: ModelHouseRouteDriftResult, entries: tuple[str, ...], failure: str
    ) -> ModelHouseRouteDriftResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelHouseRouteDriftResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "house_route_drift_run_completed"
        if result.outcome is EnumHouseRouteDriftOutcome.OK
        else "house_route_drift_run_failed"
    ]
    return [
        (topics["house_route_drift_run_started"], {"correlation_id": cid}),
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
    "HandlerHouseRouteDrift",
    "events_for",
    "reconcile_house_routes",
]
