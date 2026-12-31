# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The firing-alerts condition: a firing Prometheus rule reaches the alerts channel (OMN-23934).

The overlay names the rules. Each firing series of a named rule is one alarm, subject ``<rule>/<label=value,...>``. A read
that fails, a named rule Prometheus does not hold and a named rule it has not evaluated cleanly are INDETERMINATE, never
OK, so a renamed or broken rule is not mistaken for a quiet one. An episode ends when its series stops firing, and only
under a rule that was judged.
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
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_firing_alerts import (
    EnumFiringAlertsOutcome,
    ModelAlertRuleRead,
    ModelAlertRulesRequest,
    ModelFiringAlertsCommand,
    ModelFiringAlertsResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelFiringAlertsSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    AlertRulesUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolAlertRuleReader,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "firing_alerts"

_EXIT: dict[EnumFiringAlertsOutcome, int] = {
    EnumFiringAlertsOutcome.OK: 0,
    EnumFiringAlertsOutcome.ALARM: 2,
    EnumFiringAlertsOutcome.INDETERMINATE: 3,
}


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


class HandlerFiringAlerts:
    """Alarm once for each firing series of each rule the overlay names."""

    def __init__(
        self,
        *,
        settings: ModelFiringAlertsSettings,
        reader: ProtocolAlertRuleReader,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._delivery = delivery

    def handle(self, request: ModelFiringAlertsCommand) -> ModelFiringAlertsResult:
        alarms: dict[str, str] = {}
        reasons: list[str] = []
        judged: list[str] = []
        try:
            rules = self._reader.handle(
                ModelAlertRulesRequest(
                    url=self._settings.prometheus_url,
                    timeout_seconds=self._settings.timeout_seconds,
                )
            ).rules
        except AlertRulesUnreadableError as exc:
            reasons.append("unreadable:rules")
            evidence = str(exc)
        else:
            for name in self._settings.alert_names:
                named = [rule for rule in rules if rule.name == name]
                alarms.update(self._firing(name, named))
                if not named:
                    reasons.append(f"no-rule:{name}")
                elif any(rule.health != "ok" for rule in named):
                    reasons.append(f"rule-not-evaluated:{name}")
                else:
                    judged.append(f"{name}/")
            evidence = (
                f"{len(rules)} alert rules read, {len(self._settings.alert_names)} named, "
                f"{len(alarms)} series firing"
            )
        if alarms:
            outcome = EnumFiringAlertsOutcome.ALARM
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif reasons:
            outcome = EnumFiringAlertsOutcome.INDETERMINATE
            failure = "indeterminate:" + ";".join(reasons)
        else:
            outcome = EnumFiringAlertsOutcome.OK
            failure = ""
        result = ModelFiringAlertsResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(f"{subject}: {detail}" for subject, detail in alarms.items()),
            reasons=tuple(reasons),
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result, alarms, tuple(judged))

    @staticmethod
    def _firing(name: str, rules: list[ModelAlertRuleRead]) -> dict[str, str]:
        """``subject -> detail`` of every firing series of the rules that carry one name."""
        found: dict[str, str] = {}
        for rule in rules:
            for series in rule.firing:
                labels = ",".join(f"{k}={v}" for k, v in sorted(series.labels.items()))
                found[f"{name}/{labels}"] = (
                    f"{series.summary or name}; firing since {series.active_since}"
                )
        return found

    def _deliver(
        self,
        request: ModelFiringAlertsCommand,
        result: ModelFiringAlertsResult,
        alarms: Mapping[str, str],
        judged: tuple[str, ...],
    ) -> ModelFiringAlertsResult:
        """Hand the verdict to the alarm delivery; a probe never delivers."""
        if self._delivery is None or not request.write:
            return result
        try:
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(
                        ModelLabAlarm(
                            condition=CONDITION, subject=subject, detail=detail
                        )
                        for subject, detail in alarms.items()
                    ),
                    evidence=result.evidence,
                    cleared_scopes=judged,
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
        result: ModelFiringAlertsResult, entries: tuple[str, ...], failure: str
    ) -> ModelFiringAlertsResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelFiringAlertsResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "firing_alerts_run_completed"
        if result.outcome is EnumFiringAlertsOutcome.OK
        else "firing_alerts_run_failed"
    ]
    return [
        (topics["firing_alerts_run_started"], {"correlation_id": cid}),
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


def run_tick(
    verb: str,
    settings: ModelFiringAlertsSettings | None,
    reader: ProtocolAlertRuleReader,
    delivery: ProtocolAlarmDelivery | None,
    out: Callable[[str], object],
) -> int:
    """One firing-alerts tick: the run's events and lines, and its exit code."""
    if settings is None:
        out(
            "LAB-ALARM-REFUSED firing_alerts: the overlay has no firing_alerts block; "
            "the other verbs do not need it\n"
        )
        return 1
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    handler = HandlerFiringAlerts(settings=settings, reader=reader, delivery=delivery)
    result = handler.handle(
        ModelFiringAlertsCommand(
            correlation_id=f"lab-alarm-firing-alerts-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in events_for(result, load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"FIRING-ALERTS outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _EXIT[EnumFiringAlertsOutcome.ALARM]
    return _EXIT[result.outcome]


__all__ = [
    "CONDITION",
    "HandlerFiringAlerts",
    "events_for",
    "load_topics",
    "run_tick",
]
