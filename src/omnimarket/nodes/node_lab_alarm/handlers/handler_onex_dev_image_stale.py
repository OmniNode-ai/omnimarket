# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev-image-stale condition: the image the dev runtime pods run against the registry's newest tag and the newest dev merge (OMN-27647).

Two breaches, each on its own subject and on the overlay's persistence streak, as the dev-tag heartbeat does:

``newer-tag``     a registry tag newer than the oldest tag any pod with declared replicas above zero runs, and that
                  tag is older than the overlay's ``tag_lag_bound_seconds``.
``unbuilt-merge`` the newest runtime dev merge is newer than the newest registry tag (it is in no tag), and the
                  merge is older than ``merge_lag_bound_seconds``; a newer tag inside the bound ends the wait.

A workload declared at zero replicas is skipped. A source that is unreadable or empty (no tag in the registry,
no workload with replicas above zero) is INDETERMINATE, never OK and never ALARM. A tag name carries its own
UTC minute stamp (``YYYYMMDDTHHMMZ-<sha>``); a tag that carries none is not a build tag and is ignored, and a
running tag with none is INDETERMINATE because it cannot be ordered.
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
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_onex_dev_image_stale import (
    EnumOnexDevImageStaleOutcome,
    ModelOnexDevImageStaleCommand,
    ModelOnexDevImageStaleResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelOnexDevImageStaleSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    DevImageSourceUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolDevImageSource,
    ProtocolGrowthStreakStore,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "onex_dev_image_stale"

_TAG_STAMP = re.compile(r"^(\d{8}T\d{4}Z)-")


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def tag_stamp(tag: str) -> datetime | None:
    """The UTC minute a build tag names, or None for a tag that is not a build tag."""
    match = _TAG_STAMP.match(tag)
    if match is None:
        return None
    try:
        return datetime.strptime(match.group(1), "%Y%m%dT%H%MZ").replace(tzinfo=UTC)
    except ValueError:
        return None


class HandlerOnexDevImageStale:
    """Read the dev runtime's image, the registry and the newest merge; a breach alarms when its streak reaches the bound."""

    def __init__(
        self,
        *,
        settings: ModelOnexDevImageStaleSettings,
        source: ProtocolDevImageSource,
        streaks: ProtocolGrowthStreakStore,
        delivery: ProtocolAlarmDelivery | None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._source = source
        self._streaks = streaks
        self._delivery = delivery
        self._clock = clock

    def handle(
        self, request: ModelOnexDevImageStaleCommand
    ) -> ModelOnexDevImageStaleResult:
        try:
            readings = self._source.read()
        except DevImageSourceUnreadableError as exc:
            return self._finish(
                request,
                EnumOnexDevImageStaleOutcome.INDETERMINATE,
                (),
                (),
                (f"source-unreadable:{exc.source}",),
                f"the {exc.source} read failed: {exc.detail}",
            )
        running = [w for w in readings.workloads if w.replicas > 0]
        if not running:
            return self._finish(
                request,
                EnumOnexDevImageStaleOutcome.INDETERMINATE,
                (),
                (),
                ("no-running-workload",),
                "no workload with declared replicas above zero was read",
            )
        build_tags = sorted(
            (stamp, tag)
            for tag in readings.registry_tags
            if (stamp := tag_stamp(tag)) is not None
        )
        if not build_tags:
            return self._finish(
                request,
                EnumOnexDevImageStaleOutcome.INDETERMINATE,
                (),
                (),
                ("registry-empty",),
                "the registry holds no build tag",
            )
        running_stamps = [(tag_stamp(w.tag), w) for w in running]
        if any(stamp is None for stamp, _ in running_stamps):
            unparsed = next(w.tag for stamp, w in running_stamps if stamp is None)
            return self._finish(
                request,
                EnumOnexDevImageStaleOutcome.INDETERMINATE,
                (),
                (),
                ("running-tag-unordered",),
                f"the running tag {unparsed} names no build time",
            )
        oldest_stamp, oldest = min(
            ((s, w) for s, w in running_stamps if s is not None), key=lambda p: p[0]
        )
        newest_stamp, newest_tag = build_tags[-1]
        now = self._clock()
        settings = self._settings
        digests = {w.image_id for w in running}
        readings_out = [
            f"running {len(running)} workloads, oldest tag {oldest.tag} "
            f"({len(digests)} image ids); newest tag {newest_tag}; "
            f"newest merge {readings.newest_merge_at.isoformat()}"
        ]
        breaches: dict[str, str] = {}
        if newest_stamp > oldest_stamp:
            lag = (now - newest_stamp).total_seconds()
            if lag > settings.tag_lag_bound_seconds:
                breaches["newer-tag"] = (
                    f"the registry holds {newest_tag} for {lag:.0f}s, past the "
                    f"{settings.tag_lag_bound_seconds:g}s bound, and workload "
                    f"{oldest.name} still runs {oldest.tag}"
                )
        merged = readings.newest_merge_at
        if merged.tzinfo is None:
            merged = merged.replace(tzinfo=UTC)
        if merged > newest_stamp:
            age = (now - merged).total_seconds()
            if age > settings.merge_lag_bound_seconds:
                breaches["unbuilt-merge"] = (
                    f"the newest dev merge, at {merged.isoformat()} ({age:.0f}s ago), is in "
                    f"no registry tag: the newest is {newest_tag}, and no newer tag came "
                    f"within the {settings.merge_lag_bound_seconds:g}s bound"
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
                alarms.append(f"dev-image-stale:{subject}: {detail}")
            else:
                reasons.append(f"waiting:{subject}: run {streak} of {bound}")
        if request.write:
            to_save = {k: v for k, v in stored.items() if k not in _SUBJECTS}
            to_save.update(kept)
            self._streaks.save(to_save)
        outcome = (
            EnumOnexDevImageStaleOutcome.ALARM
            if alarms
            else EnumOnexDevImageStaleOutcome.OK
        )
        return self._finish(
            request,
            outcome,
            tuple(readings_out),
            tuple(alarms),
            tuple(reasons),
            "; ".join(readings_out),
        )

    def _finish(
        self,
        request: ModelOnexDevImageStaleCommand,
        outcome: EnumOnexDevImageStaleOutcome,
        readings: tuple[str, ...],
        alarms: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelOnexDevImageStaleResult:
        failure = ""
        if outcome is EnumOnexDevImageStaleOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumOnexDevImageStaleOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelOnexDevImageStaleResult(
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
        request: ModelOnexDevImageStaleCommand,
        result: ModelOnexDevImageStaleResult,
    ) -> ModelOnexDevImageStaleResult:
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


_SUBJECTS = ("newer-tag", "unbuilt-merge")


def _with_failure(
    result: ModelOnexDevImageStaleResult, entries: tuple[str, ...], failure: str
) -> ModelOnexDevImageStaleResult:
    return result.model_copy(
        update={
            "delivery": entries,
            "failure": f"{result.failure}; {failure}" if result.failure else failure,
        }
    )


def events_for(
    result: ModelOnexDevImageStaleResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "onex_dev_image_stale_run_completed"
        if result.outcome is EnumOnexDevImageStaleOutcome.OK
        else "onex_dev_image_stale_run_failed"
    ]
    return [
        (topics["onex_dev_image_stale_run_started"], {"correlation_id": cid}),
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
    "HandlerOnexDevImageStale",
    "events_for",
    "load_topics",
    "tag_stamp",
]
