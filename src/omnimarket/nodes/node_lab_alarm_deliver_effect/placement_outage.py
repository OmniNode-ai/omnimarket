# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a lab-wide placement outage from the pool's placement attempts (OMN-27317).

The reading is pure: the clock is the request's ``as_of`` and both bounds are overlay keys. Inside the window, one
successful placement reads OK. No success and one error class refused at least the minimum number of
times reads ALARM, naming that class, its hosts and its first and last refusal since the last success.
Anything else (no attempts, or too few of one class) reads INDETERMINATE: it neither raises nor clears.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid5

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.lab_alarm_delivery import (
    PLACEMENT_OUTAGE_CONDITION,
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    EnumDeliveryStep,
    ModelAlarmDelivery,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
    ModelPlacementAttempt,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelPlacementOutageSettings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    FiveWhysStartError,
    ProtocolDeliveryStateStore,
    ProtocolFiveWhysStarter,
)

_OUTAGE = "placement_outage"
_PENDING = "five_whys_pending"
_STARTED = "five_whys_started"
_SUBJECT = "lab-pool-%Y%m%dT%H%M%SZ"
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_FAILURE_LIMIT = 300


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime(_STAMP)


class ModelPlacementOutageRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    attempts: tuple[ModelPlacementAttempt, ...]
    as_of: AwareDatetime


class ModelPlacementOutageReading(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumDeliveryCondition
    error_class: str = ""
    hosts: tuple[str, ...] = ()
    first_at: datetime | None = None
    last_at: datetime | None = None
    refusals: int = 0


def read_placement_outage(
    settings: ModelPlacementOutageSettings, request: ModelPlacementOutageRequest
) -> ModelPlacementOutageReading:
    window = timedelta(seconds=settings.placement_outage_window_seconds)
    seen = sorted(
        (a for a in request.attempts if a.at <= request.as_of),
        key=lambda a: a.at,
    )
    recent = [a for a in seen if a.at > request.as_of - window]
    if any(a.placed for a in recent):
        return ModelPlacementOutageReading(outcome=EnumDeliveryCondition.OK)
    counts = Counter(a.error_class for a in recent)
    if (
        not counts
        or counts.most_common(1)[0][1] < settings.placement_outage_min_refusals
    ):
        return ModelPlacementOutageReading(outcome=EnumDeliveryCondition.INDETERMINATE)
    # A tie goes to the class refused first: most_common keeps first-seen order.
    error_class = counts.most_common(1)[0][0]
    last_success = max((a.at for a in seen if a.placed), default=None)
    matched = [
        a
        for a in seen
        if a.error_class == error_class
        and not a.placed
        and (last_success is None or a.at > last_success)
    ]
    return ModelPlacementOutageReading(
        outcome=EnumDeliveryCondition.ALARM,
        error_class=error_class,
        hosts=tuple(sorted({a.host for a in matched})),
        first_at=matched[0].at,
        last_at=matched[-1].at,
        refusals=len(matched),
    )


class PlacementOutageEpisodes:
    """The outage in front of one delivery: what to hand it, and the five whys lane of each episode.

    The episode's subject is fixed when the outage is first read and kept until it clears, so a
    still-open outage stays one episode and a later outage is a new one. A lane start that fails is
    retried on every later request until it succeeds.
    """

    def __init__(
        self,
        *,
        settings: ModelPlacementOutageSettings,
        request_namespace: str,
        five_whys: ProtocolFiveWhysStarter,
        state: ProtocolDeliveryStateStore,
    ) -> None:
        self._settings = settings
        self._namespace = request_namespace
        self._five_whys = five_whys
        self._state = state

    def derive(
        self, request: ModelLabAlarmDeliveryRequest, now: datetime
    ) -> ModelLabAlarmDeliveryRequest:
        """The request to deliver; the episode is kept before anything is posted."""
        loaded = self._state.load()
        outage: dict[str, str] = dict(loaded.get(_OUTAGE, {}))
        pending: dict[str, dict[str, str]] = dict(loaded.get(_PENDING, {}))
        started: dict[str, str] = dict(loaded.get(_STARTED, {}))
        derived = self._read(request, outage, now)
        if derived.outcome is EnumDeliveryCondition.OK:
            outage.clear()
            started.clear()
        for alarm in derived.alarms:
            if alarm.key not in started:
                pending.setdefault(
                    alarm.key, {"subject": alarm.subject, "detail": alarm.detail}
                )
        self._save(outage, pending, started)
        return derived

    def finish(
        self, result: ModelLabAlarmDeliveryResult, now: datetime
    ) -> ModelLabAlarmDeliveryResult:
        """Start every five whys lane still owed and report each on its delivery."""
        loaded = self._state.load()
        pending: dict[str, dict[str, str]] = dict(loaded.get(_PENDING, {}))
        started: dict[str, str] = dict(loaded.get(_STARTED, {}))
        steps = {d.key: d for d in result.deliveries}
        for key, entry in tuple(pending.items()):
            step, failure = self._start(key, entry)
            if step is EnumDeliveryStep.DELIVERED:
                del pending[key]
                started[key] = _iso(now)
            prior = steps.get(
                key,
                ModelAlarmDelivery(
                    key=key,
                    channel=EnumDeliveryStep.NOT_DUE,
                    ledger=EnumDeliveryStep.NOT_DUE,
                ),
            )
            steps[key] = prior.model_copy(
                update={
                    "five_whys": step,
                    "failure": "; ".join(
                        part for part in (prior.failure, failure) if part
                    ),
                }
            )
        self._save(dict(loaded.get(_OUTAGE, {})), pending, started)

        deliveries = tuple(steps.values())
        failure = "; ".join(f"{d.key}: {d.failure}" for d in deliveries if d.failure)
        outcome = result.outcome
        if failure:
            outcome = EnumDeliveryOutcome.FAILED
        elif any(d.five_whys is EnumDeliveryStep.DELIVERED for d in deliveries):
            outcome = EnumDeliveryOutcome.DELIVERED
        return result.model_copy(
            update={
                "outcome": outcome,
                "deliveries": deliveries,
                "failure": failure or result.failure,
            }
        )

    def _save(
        self,
        outage: Mapping[str, str],
        pending: Mapping[str, Mapping[str, str]],
        started: Mapping[str, str],
    ) -> None:
        saved: dict[str, Any] = {
            _OUTAGE: outage,
            _PENDING: pending,
            _STARTED: started,
        }
        self._state.save(saved)

    def _read(
        self,
        request: ModelLabAlarmDeliveryRequest,
        outage: dict[str, str],
        now: datetime,
    ) -> ModelLabAlarmDeliveryRequest:
        """The request the placement attempts amount to: one alarm for the whole pool, or none."""
        reading = read_placement_outage(
            self._settings,
            ModelPlacementOutageRequest(attempts=request.placement_attempts, as_of=now),
        )
        alarms: tuple[ModelLabAlarm, ...] = ()
        evidence = request.evidence
        if reading.first_at is not None and reading.last_at is not None:
            subject = outage.setdefault(
                "subject", reading.first_at.astimezone(UTC).strftime(_SUBJECT)
            )
            detail = (
                f"no placement succeeded in {self._settings.placement_outage_window_seconds}s; "
                f"error class {reading.error_class} refused {reading.refusals} times "
                f"on hosts {', '.join(reading.hosts)}; first {_iso(reading.first_at)}, "
                f"last {_iso(reading.last_at)}"
            )
            alarms = (
                ModelLabAlarm(
                    condition=PLACEMENT_OUTAGE_CONDITION,
                    subject=subject,
                    detail=detail,
                ),
            )
            evidence = evidence or detail
        return request.model_copy(
            update={
                "outcome": reading.outcome,
                "alarms": alarms,
                "evidence": evidence,
                "placement_attempts": (),
            }
        )

    def _start(
        self, key: str, entry: Mapping[str, str]
    ) -> tuple[EnumDeliveryStep, str]:
        settings = self._settings
        # One lane name per episode, so a repeated start is the same lane.
        ident = uuid5(UUID(self._namespace), f"five-whys|{key}")
        try:
            self._five_whys.start(
                lane=f"{settings.five_whys_lane_prefix}-{ident.hex[:8]}",
                ticket=settings.five_whys_ticket,
                brief=settings.five_whys_brief_template.format(
                    subject=entry["subject"], detail=entry["detail"]
                ),
            )
        except FiveWhysStartError as exc:
            return EnumDeliveryStep.FAILED, f"five-whys: {str(exc)[:_FAILURE_LIMIT]}"
        return EnumDeliveryStep.DELIVERED, ""


__all__ = [
    "ModelPlacementOutageReading",
    "ModelPlacementOutageRequest",
    "PlacementOutageEpisodes",
    "read_placement_outage",
]
