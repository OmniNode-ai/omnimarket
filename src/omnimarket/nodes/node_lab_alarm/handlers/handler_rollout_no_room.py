# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rollout-no-room condition: a rollout pod unschedulable past the bound (OMN-28116).

A rollout whose pod finds no room on any node stays Pending with a PodScheduled condition of
reason Unschedulable. The pod list is read through kubectl; each deployment with a pod waiting
longer than the bound alarms once, naming the short resources. A pod list that cannot be read is
INDETERMINATE, never OK.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_rollout_no_room import (
    EnumRolloutNoRoomOutcome,
    ModelRolloutNoRoomCommand,
    ModelRolloutNoRoomResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelRolloutNoRoomSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    ProtocolAlarmDelivery,
    ProtocolRolloutPodReader,
    RolloutPodsUnreadableError,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "rollout_no_room"

_DETAIL_LIMIT: int = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))[
    "rollout_no_room_bounds"
]["detail_limit"]

#: The scheduler's two ways of saying a node has no room: a resource by name, or its pod slots.
_SHORT = re.compile(r"Insufficient ([A-Za-z0-9./_-]+)|Too many pods")
_HASH_LABELS = ("pod-template-hash", "rollouts-pod-template-hash")


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _parse_time(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        raise RolloutPodsUnreadableError("unreadable lastTransitionTime")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise RolloutPodsUnreadableError("unreadable lastTransitionTime") from None


def _items(document: str) -> list[object]:
    try:
        data = json.loads(document)
    except ValueError:
        raise RolloutPodsUnreadableError("the answer is not JSON") from None
    if not isinstance(data, Mapping) or not isinstance(data.get("items"), list):
        raise RolloutPodsUnreadableError("the answer has no items list")
    items: list[object] = data["items"]
    return items


def _rollout_subject(metadata: Mapping[str, object]) -> str:
    """``namespace/deployment`` for a pod of a rollout, else empty."""
    labels = metadata.get("labels") or {}
    owners = metadata.get("ownerReferences") or []
    if not isinstance(labels, Mapping) or not isinstance(owners, list):
        return ""
    hash_value = next((str(labels[k]) for k in _HASH_LABELS if labels.get(k)), "")
    if not hash_value:
        return ""
    for owner in owners:
        if isinstance(owner, Mapping) and owner.get("kind") == "ReplicaSet":
            deployment = str(owner.get("name") or "").removesuffix(f"-{hash_value}")
            if deployment:
                return f"{metadata['namespace']}/{deployment}"
    return ""


def _unschedulable(status: Mapping[str, object]) -> tuple[str, datetime] | None:
    """The scheduler's message and since when, for a pod it cannot place."""
    conditions = status.get("conditions") or []
    if not isinstance(conditions, list):
        return None
    for condition in conditions:
        if (
            isinstance(condition, Mapping)
            and condition.get("type") == "PodScheduled"
            and condition.get("status") == "False"
            and condition.get("reason") == "Unschedulable"
        ):
            return (
                str(condition.get("message") or ""),
                _parse_time(condition.get("lastTransitionTime")),
            )
    return None


def _short_resources(message: str) -> list[str]:
    """The resources the message reports short, in the order it names them."""
    return [(m.group(1) or "pods").rstrip(".") for m in _SHORT.finditer(message)]


@dataclass
class _Rollouts:
    """What one pod list says: the rollouts seen, those waiting for room and their unschedulable pods."""

    seen: set[str] = field(default_factory=set)
    #: subject -> (wait in seconds, pod name, scheduler message) of each unschedulable pod.
    waiting: dict[str, list[tuple[float, str, str]]] = field(default_factory=dict)


def _read_rollouts(document: str, now: datetime) -> _Rollouts:
    rollouts = _Rollouts()
    for pod in _items(document):
        metadata = pod.get("metadata") if isinstance(pod, Mapping) else None
        if (
            not isinstance(pod, Mapping)
            or not isinstance(metadata, Mapping)
            or not metadata.get("name")
            or not metadata.get("namespace")
        ):
            raise RolloutPodsUnreadableError(
                "a pod entry has no metadata name and namespace"
            )
        status = pod.get("status") or {}
        subject = _rollout_subject(metadata)
        if not subject or not isinstance(status, Mapping):
            continue
        if status.get("phase") in ("Succeeded", "Failed"):
            continue
        rollouts.seen.add(subject)
        found = _unschedulable(status)
        if found is not None:
            message, since = found
            rollouts.waiting.setdefault(subject, []).append(
                ((now - since).total_seconds(), str(metadata["name"]), message)
            )
    return rollouts


class HandlerRolloutNoRoom:
    """Alarm once per deployment whose pod has waited unschedulable past the bound."""

    def __init__(
        self,
        *,
        settings: ModelRolloutNoRoomSettings,
        reader: ProtocolRolloutPodReader,
        clock: Callable[[], datetime],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._clock = clock
        self._delivery = delivery

    def handle(self, request: ModelRolloutNoRoomCommand) -> ModelRolloutNoRoomResult:
        try:
            rollouts = _read_rollouts(
                self._reader.read_pods(
                    self._settings.kubectl_command, self._settings.timeout_seconds
                ),
                self._clock(),
            )
        except RolloutPodsUnreadableError as exc:
            result = ModelRolloutNoRoomResult(
                correlation_id=request.correlation_id,
                outcome=EnumRolloutNoRoomOutcome.INDETERMINATE,
                alarms=(),
                reasons=("unreadable:pod-list",),
                evidence=f"pod list unreadable: {exc}",
                failure="indeterminate:unreadable:pod-list",
            )
            return self._deliver(
                request, result, (), EnumDeliveryCondition.INDETERMINATE
            )
        breaching: dict[str, str] = {}
        for subject, pods in sorted(rollouts.waiting.items()):
            over = [
                pod
                for pod in pods
                if pod[0] > self._settings.unschedulable_bound_seconds
            ]
            if over:
                breaching[subject] = self._alarm_line(subject, over)
        reasons = tuple(breaching)
        if breaching:
            outcome = EnumRolloutNoRoomOutcome.ALARM
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
            condition = EnumDeliveryCondition.ALARM
        else:
            outcome = EnumRolloutNoRoomOutcome.OK
            failure = ""
            # The delivery's OK ends every episode, so a pod still waiting inside the bound withholds it.
            condition = (
                EnumDeliveryCondition.INDETERMINATE
                if rollouts.waiting
                else EnumDeliveryCondition.OK
            )
        result = ModelRolloutNoRoomResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(breaching.values()),
            reasons=reasons,
            evidence=(
                f"{len(rollouts.seen)} rollouts read, {len(rollouts.waiting)} with an "
                f"unschedulable pod, {len(breaching)} past the bound"
            ),
            failure=failure,
        )
        placed = tuple(sorted(rollouts.seen - set(rollouts.waiting)))
        return self._deliver(request, result, placed, condition)

    @staticmethod
    def _alarm_line(subject: str, pods: list[tuple[float, str, str]]) -> str:
        """One line for a rollout: every resource its pods report short, and its longest wait."""
        short = dict.fromkeys(
            name for _, _, message in pods for name in _short_resources(message)
        )
        said = f"short of {', '.join(short)}" if short else "no short resource named"
        wait, pod, message = max(pods, key=lambda item: item[0])
        line = f"{said}; pod {pod} unschedulable for {int(wait)}s: {message}"
        return f"{subject}: {line[:_DETAIL_LIMIT]}"

    def _deliver(
        self,
        request: ModelRolloutNoRoomCommand,
        result: ModelRolloutNoRoomResult,
        cleared_subjects: tuple[str, ...],
        delivery_condition: EnumDeliveryCondition,
    ) -> ModelRolloutNoRoomResult:
        """Hand the verdict to the alarm delivery; a probe never delivers."""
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
                    outcome=delivery_condition,
                    alarms=tuple(typed),
                    evidence=result.evidence,
                    cleared_subjects=cleared_subjects,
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
        result: ModelRolloutNoRoomResult, entries: tuple[str, ...], failure: str
    ) -> ModelRolloutNoRoomResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelRolloutNoRoomResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "rollout_no_room_run_completed"
        if result.outcome is EnumRolloutNoRoomOutcome.OK
        else "rollout_no_room_run_failed"
    ]
    return [
        (topics["rollout_no_room_run_started"], {"correlation_id": cid}),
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
    "HandlerRolloutNoRoom",
    "events_for",
    "load_topics",
]
