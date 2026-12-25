# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host-down condition: a lab host that stops answering raises an alarm that reaches a person (OMN-28167).

A lab worker shut itself down and was flagged within minutes by the lab's metrics server, which has no alert
receiver, so nobody was told for hours. This condition probes every available row of the one lab host table by a
TCP connect from wherever it runs and hands its verdict to the alarm delivery, so it depends on no metrics server,
on no store on the host it reports and on no single observer: any number of hosts run it, each keeping its own
episode. The down rule is node_host_down_compute's. A table that cannot be read, or an observer that reaches no
host for the bound, is an alarm about the observer, never silence.
"""

from __future__ import annotations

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
from omnimarket.models.model_host_down import (
    EnumHostState,
    ModelHostDownReading,
    ModelHostDownRequest,
    ModelHostDownRules,
    ModelHostObservation,
)
from omnimarket.nodes.node_host_down_reading_effect.protocols import (
    ProtocolHostProber,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_host_down import (
    EnumHostDownAlarmOutcome,
    ModelHostDownAlarmCommand,
    ModelHostDownAlarmResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelHostDownAlarmSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolGrowthStreakStore,
    ProtocolHostDownCompute,
    ProtocolLabHostTable,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "host_down"
_TABLE = "lab-host-table"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _stamp(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, tz=UTC)


class HandlerHostDownAlarm:
    """Probe every available lab host; each one silent past the bound alarms."""

    def __init__(
        self,
        *,
        settings: ModelHostDownAlarmSettings,
        table_source: Callable[[], ProtocolLabHostTable],
        prober: ProtocolHostProber,
        compute: ProtocolHostDownCompute,
        address_of: Callable[[str], str],
        failures: ProtocolGrowthStreakStore,
        delivery: ProtocolAlarmDelivery | None,
        observer: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._table_source = table_source
        self._prober = prober
        #: The down rule, node_host_down_compute's.
        self._compute = compute
        #: The address a table target is dialled at; raises OSError when the local config gives none.
        self._address_of = address_of
        #: Each silent subject's first failed probe, in epoch seconds.
        self._failures = failures
        self._delivery = delivery
        self._observer = observer
        self._clock = clock

    def handle(self, request: ModelHostDownAlarmCommand) -> ModelHostDownAlarmResult:
        settings = self._settings
        now = self._clock()
        stored = self._failures.load()
        breaches: dict[str, str] = {}
        waiting: list[str] = []
        unmeasured: list[str] = []
        answered: list[str] = []
        recovered: list[str] = []
        rows = []
        try:
            rows = [row for row in self._table_source().hosts if row.available]
            if not rows:
                breaches[_TABLE] = "the lab host table lists no host to watch"
            else:
                recovered.append(_TABLE)
        except (
            Exception
        ) as exc:  # an unread table watches nothing, so it is never healthy
            breaches[_TABLE] = (
                f"the lab host table could not be read ({type(exc).__name__}: {exc}), so no host is watched "
                f"from {self._observer}"
            )

        observations = []
        for row in rows:
            try:
                address = self._address_of(row.target)
            except OSError:  # dialled by the name it carries, so an unknown host reads silent, never skipped
                address = row.target.split("@", 1)[-1]
            try:
                probe_ok = self._prober.probe(
                    row.name,
                    address,
                    settings.probe_port,
                    settings.probe_timeout_seconds,
                )
            except Exception:  # a probe that could not run reads unknown, never down
                probe_ok = None
            first = stored.get(row.name)
            observations.append(
                ModelHostObservation(
                    host_name=row.name,
                    probe_ok=probe_ok,
                    first_failed_at=None if first is None else _stamp(first),
                    advertised_at=None,
                )
            )

        reading: ModelHostDownReading = self._compute.handle(
            ModelHostDownRequest(
                evaluated_at=now,
                rules=ModelHostDownRules(
                    down_bound_s=settings.down_after_seconds,
                    unknown_when_no_host_answers=settings.unknown_when_no_host_answers,
                ),
                observations=tuple(observations),
            )
        )
        probes = {o.host_name: o.probe_ok for o in observations}
        for host in reading.readings:
            name = host.host_name
            if host.state is EnumHostState.UP:
                answered.append(name)
                stored.pop(name, None)
                continue
            if host.state is EnumHostState.UNKNOWN:
                if probes[name] is None:
                    unmeasured.append(name)
                continue
            if host.first_failed_at is not None:
                stored[name] = int(host.first_failed_at.timestamp())
            if host.state is EnumHostState.DOWN:
                breaches[name] = (
                    f"does not answer on port {settings.probe_port}: {host.reason}, silent since "
                    f"{_stamp(stored[name]).isoformat()}; seen from {self._observer}"
                )
            else:
                waiting.append(name)

        observer = f"observer:{self._observer}"
        if observations and all(o.probe_ok is False for o in observations):
            first = stored.setdefault(observer, int(now.timestamp()))
            silent = now.timestamp() - first
            if silent >= settings.down_after_seconds:
                breaches[observer] = (
                    f"{self._observer} reaches none of the {len(observations)} lab hosts for {silent:.0f}s: "
                    "its own link or every host is down"
                )
            else:
                waiting.append(observer)
        elif answered:
            stored.pop(observer, None)
            recovered.append(observer)

        evidence = f"{len(answered)} of {len(rows)} lab hosts answered {self._observer}"
        if breaches:
            evidence += "; ALARM: " + ", ".join(breaches)
        if unmeasured:
            evidence += "; not measured: " + ", ".join(unmeasured)
        if breaches:
            outcome = EnumHostDownAlarmOutcome.ALARM
            reasons = tuple(breaches)
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif unmeasured:
            outcome = EnumHostDownAlarmOutcome.INDETERMINATE
            reasons = tuple(f"unmeasured:{name}" for name in unmeasured)
            failure = "indeterminate:" + ";".join(reasons)
        else:
            outcome = EnumHostDownAlarmOutcome.OK
            reasons = tuple(f"waiting:{name}" for name in waiting)
            failure = ""
        result = ModelHostDownAlarmResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(f"{name}: {detail}" for name, detail in breaches.items()),
            reasons=reasons,
            evidence=evidence,
            answered=tuple(answered),
            failure=failure,
        )
        if not request.write:
            return result
        self._failures.save(stored)
        return self._deliver(result, (*answered, *recovered))

    def _deliver(
        self, result: ModelHostDownAlarmResult, cleared: tuple[str, ...]
    ) -> ModelHostDownAlarmResult:
        """Hand the verdict to the alarm delivery; a down host with no delivery wired is a named failure."""
        if self._delivery is None:
            if result.outcome is not EnumHostDownAlarmOutcome.ALARM:
                return result
            return self._with_delivery_failure(
                result, (), "delivery-unavailable:no-destination"
            )
        try:
            typed = []
            for line in result.alarms:
                subject, _, detail = line.partition(": ")
                typed.append(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
                )
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=result.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
                    evidence=result.evidence,
                    cleared_subjects=cleared,
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            + ("" if d.fallback.value == "not-due" else f" fallback={d.fallback.value}")
            for d in reply.deliveries
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelHostDownAlarmResult, entries: tuple[str, ...], failure: str
    ) -> ModelHostDownAlarmResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelHostDownAlarmResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "host_down_run_completed"
        if result.outcome is EnumHostDownAlarmOutcome.OK
        else "host_down_run_failed"
    ]
    return [
        (topics["host_down_run_started"], {"correlation_id": cid}),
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
    "HandlerHostDownAlarm",
    "events_for",
    "load_topics",
]
