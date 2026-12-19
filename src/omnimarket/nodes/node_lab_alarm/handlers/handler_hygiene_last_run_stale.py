# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hygiene-last-run-stale condition: checks each host's disk hygiene evidence file age.

For each host the overlay lists, reads the mtime of the host's disk hygiene evidence file
and the host clock; if now - mtime > max_age_seconds the host breaches under subject
`host:<name>`. A missing evidence file is a breach with subject `host:<name>` and reason
`no-last-run`. A host that cannot be reached, a timeout, a non-zero exit other than the
missing-file case, or output that is not two integers is INDETERMINATE (never ALARM, never OK).
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_hygiene_last_run_stale import (
    EnumHygieneLastRunStaleOutcome,
    ModelHygieneLastRunStaleCommand,
    ModelHygieneLastRunStaleResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelHygieneLastRunStaleSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    HygieneSourceUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolGrowthStreakStore,
    ProtocolHygieneLastRunSource,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "hygiene_last_run_stale"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


class HandlerHygieneLastRunStale:
    """Read each host's hygiene evidence; a breach alarms when its streak reaches the bound."""

    def __init__(
        self,
        *,
        settings: ModelHygieneLastRunStaleSettings,
        source: ProtocolHygieneLastRunSource,
        streaks: ProtocolGrowthStreakStore,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._source = source
        self._streaks = streaks
        self._delivery = delivery

    def handle(
        self, request: ModelHygieneLastRunStaleCommand
    ) -> ModelHygieneLastRunStaleResult:
        settings = self._settings
        readings_out: list[str] = []
        breaches: dict[str, str] = {}
        indeterminate_reasons: list[str] = []

        for host in settings.hosts:
            try:
                missing, mtime, host_clock = self._source.read(host.name)
            except HygieneSourceUnreadableError:
                indeterminate_reasons.append(f"host-unreachable:{host.name}")
                continue

            if missing:
                breaches[f"host:{host.name}"] = (
                    f"no-last-run: evidence file not found on {host.name}"
                )
                readings_out.append(f"host {host.name}: missing evidence file")
                continue

            age = host_clock - mtime
            readings_out.append(f"host {host.name}: age {age}s")

            if age > settings.max_age_seconds:
                breaches[f"host:{host.name}"] = (
                    f"evidence age {age}s exceeds bound {settings.max_age_seconds:g}s on {host.name}"
                )

        if indeterminate_reasons:
            return self._finish(
                request,
                EnumHygieneLastRunStaleOutcome.INDETERMINATE,
                tuple(readings_out),
                (),
                tuple(indeterminate_reasons),
                "; ".join(indeterminate_reasons),
            )

        stored = self._streaks.load()
        bound = settings.persistence.persist_runs
        alarms: list[str] = []
        reasons: list[str] = []
        kept: dict[str, int] = {}

        for subject, detail in breaches.items():
            streak = stored.get(subject, 0) + 1
            kept[subject] = streak
            if streak >= bound:
                alarms.append(f"{subject}: {detail}")
            else:
                reasons.append(f"waiting:{subject}: run {streak} of {bound}")

        if request.write:
            to_save = {k: v for k, v in stored.items() if not k.startswith("host:")}
            to_save.update(kept)
            self._streaks.save(to_save)

        outcome = (
            EnumHygieneLastRunStaleOutcome.ALARM
            if alarms
            else EnumHygieneLastRunStaleOutcome.OK
        )
        return self._finish(
            request,
            outcome,
            tuple(readings_out),
            tuple(alarms),
            tuple(reasons),
            "; ".join(readings_out) if readings_out else "no hosts checked",
        )

    def _finish(
        self,
        request: ModelHygieneLastRunStaleCommand,
        outcome: EnumHygieneLastRunStaleOutcome,
        readings: tuple[str, ...],
        alarms: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelHygieneLastRunStaleResult:
        failure = ""
        if outcome is EnumHygieneLastRunStaleOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumHygieneLastRunStaleOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelHygieneLastRunStaleResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            readings=readings,
            alarms=alarms,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self,
        request: ModelHygieneLastRunStaleCommand,
        result: ModelHygieneLastRunStaleResult,
    ) -> ModelHygieneLastRunStaleResult:
        """Hand the verdict to the alarm delivery; a probe never delivers. An OK is handed over too: it clears an episode."""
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
            return _with_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            for d in reply.deliveries
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return _with_failure(result, entries, f"delivery-failed:{reply.failure}")
        return result.model_copy(update={"delivery": entries})


def _with_failure(
    result: ModelHygieneLastRunStaleResult, entries: tuple[str, ...], failure: str
) -> ModelHygieneLastRunStaleResult:
    return result.model_copy(
        update={
            "delivery": entries,
            "failure": f"{result.failure}; {failure}" if result.failure else failure,
        }
    )


def events_for(
    result: ModelHygieneLastRunStaleResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "hygiene_last_run_stale_run_completed"
        if result.outcome is EnumHygieneLastRunStaleOutcome.OK
        else "hygiene_last_run_stale_run_failed"
    ]
    return [
        (topics["hygiene_last_run_stale_run_started"], {"correlation_id": cid}),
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
    "HandlerHygieneLastRunStale",
    "events_for",
    "load_topics",
]
