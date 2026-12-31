# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deployment-not-ready condition: a Deployment short of ready copies for longer than a bound (OMN-28596).

A lab gateway stayed not ready after a sign-in server restart and no check read its Deployment. Every Deployment of
each namespace the overlay lists is read; one whose ready copies are below the copies it wants is timed from the run
that first saw it short. It alarms, one subject per ``<namespace>/<deployment>``, once that time is longer than the
bound the settings store holds, and its episode ends when it has what it wants or is gone. An unset bound, a
namespace that was not read and a first-seen time that could not be kept are INDETERMINATE, never OK.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_lab_alarm.adapters.routed_delivery_adapters import (
    build_routed_delivery,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_deployment_not_ready import (
    EnumDeploymentNotReadyOutcome,
    ModelDeploymentNotReadyCommand,
    ModelDeploymentNotReadyResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelDeploymentNotReadySettings,
    ModelLabAlarmOverlay,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    JobsUnreadableError,
    NotReadyBoundUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolDeploymentReader,
    ProtocolGrowthStreakStore,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    NODE_NAME as DELIVERY_RECORD,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
    load_overlay,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "deployment_not_ready"


class _LiveDeploymentDelivery:
    """Read the delivery record only after a scheduled tick has saved its first-seen times."""

    def __init__(self, overlay: ModelLabAlarmOverlay) -> None:
        self._overlay = overlay

    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        from omnimarket.handlers.settings.settings_cli import open_live_settings_table

        try:
            store, _ = open_live_settings_table()
        except Exception:
            raise NodeOverlayStoreUnansweredError(
                "Cannot open the delivery settings store", overlay_id=DELIVERY_RECORD
            ) from None
        settings = load_store_setting(
            DELIVERY_RECORD, ModelDeliveryOverlay, store=store
        )
        return build_routed_delivery(settings, alarm_overlay=self._overlay).handle(
            request
        )


def _fixture_delivery(overlay: ModelLabAlarmOverlay) -> ProtocolAlarmDelivery:
    return build_routed_delivery(load_overlay(), alarm_overlay=overlay)


_DELIVERY_BUILDERS: dict[
    str, Callable[[ModelLabAlarmOverlay], ProtocolAlarmDelivery]
] = {
    "inmemory": _fixture_delivery,
    "runtime": _LiveDeploymentDelivery,
}


def deployment_delivery(overlay: ModelLabAlarmOverlay) -> ProtocolAlarmDelivery | None:
    """A scheduled deployment check reads the live bus snapshot even without a process-declared store."""
    if overlay.alarm_delivery is None or not overlay.alarm_delivery.enabled:
        return None
    return _DELIVERY_BUILDERS[overlay.bus.backend](overlay)


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _copies(document: str) -> dict[str, tuple[int, int]]:
    """Each Deployment's (wanted, ready), or raise JobsUnreadableError; a list that names none is not a reading."""
    try:
        copies = {
            str(item["metadata"]["name"]): (
                int(item["spec"].get("replicas", 1)),
                # Kubernetes omits readyReplicas when no copy is ready.
                int(item.get("status", {}).get("readyReplicas", 0)),
            )
            for item in json.loads(document)["items"]
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        raise JobsUnreadableError("the answer is not a Deployment list") from None
    if not copies:
        raise JobsUnreadableError("no Deployment was listed")
    return copies


class HandlerDeploymentNotReady:
    """Read every listed namespace's Deployments; each one short past the bound alarms."""

    def __init__(
        self,
        *,
        settings: ModelDeploymentNotReadySettings,
        reader: ProtocolDeploymentReader,
        bound: Callable[[], int],
        since: ProtocolGrowthStreakStore,
        clock: Callable[[], datetime],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._bound = bound
        #: Subject to the epoch second of the run that first saw it short.
        self._since = since
        self._clock = clock
        self._delivery = delivery

    def handle(
        self, request: ModelDeploymentNotReadyCommand
    ) -> ModelDeploymentNotReadyResult:
        unmeasured: dict[str, str] = {}
        bound: int | None = None
        try:
            bound = self._bound()
        except NotReadyBoundUnreadableError as exc:
            unmeasured["bound"] = str(exc)
        now = int(self._clock().timestamp())
        kept = self._since.load()
        first_seen = dict(kept)
        breaches: dict[str, str] = {}
        short: list[str] = []
        cleared: list[str] = []
        total = 0
        for namespace in self._settings.namespaces:
            try:
                copies = _copies(
                    self._reader.read_deployments(
                        namespace, self._settings.timeout_seconds
                    )
                )
            except JobsUnreadableError as exc:
                unmeasured[namespace] = str(exc)
                continue
            total += len(copies)
            prefix = f"{namespace}/"
            gone = [
                subject
                for subject in kept
                if subject.startswith(prefix)
                and subject.removeprefix(prefix) not in copies
            ]
            for subject in gone:
                first_seen.pop(subject, None)
                cleared.append(subject)
            for name, (wanted, ready) in sorted(copies.items()):
                subject = f"{prefix}{name}"
                if ready >= wanted:
                    first_seen.pop(subject, None)
                    cleared.append(subject)
                    continue
                age = now - first_seen.setdefault(subject, now)
                reading = f"{ready} of {wanted} ready for {age}s"
                short.append(f"{subject} {reading}")
                if bound is not None and age > bound:
                    breaches[subject] = f"{reading}, bound {bound}s"
        if request.write and first_seen != kept:
            try:
                self._since.save(first_seen)
            except OSError as exc:
                unmeasured["state-unwritable"] = type(exc).__name__
        evidence = (
            f"{total} Deployments read in "
            f"{len(self._settings.namespaces)} listed namespaces"
        )
        if short:
            evidence += "; short of ready: " + ", ".join(short)
        if unmeasured:
            evidence += "; not measured: " + "; ".join(
                f"{name} ({why})" for name, why in unmeasured.items()
            )
        if breaches:
            outcome = EnumDeploymentNotReadyOutcome.ALARM
            reasons = tuple(breaches)
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif unmeasured:
            outcome = EnumDeploymentNotReadyOutcome.INDETERMINATE
            reasons = tuple(
                name if name in ("bound", "state-unwritable") else f"unmeasured:{name}"
                for name in unmeasured
            )
            failure = "indeterminate:" + ";".join(reasons)
        else:
            outcome = EnumDeploymentNotReadyOutcome.OK
            reasons = ()
            failure = ""
        result = ModelDeploymentNotReadyResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(
                f"{subject}: {detail}" for subject, detail in breaches.items()
            ),
            reasons=reasons,
            evidence=evidence,
            cleared=tuple(cleared),
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self,
        request: ModelDeploymentNotReadyCommand,
        result: ModelDeploymentNotReadyResult,
    ) -> ModelDeploymentNotReadyResult:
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
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
                    evidence=result.evidence,
                    cleared_subjects=result.cleared,
                )
            )
        except (ValueError, OSError) as exc:
            failure = f"delivery-unavailable:{type(exc).__name__}"
            return self._with_delivery_failure(result, (failure,), failure)
        entries = tuple(d.line() for d in reply.deliveries)
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelDeploymentNotReadyResult,
        entries: tuple[str, ...],
        failure: str,
    ) -> ModelDeploymentNotReadyResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelDeploymentNotReadyResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "deployment_not_ready_run_completed"
        if result.outcome is EnumDeploymentNotReadyOutcome.OK and not result.failure
        else "deployment_not_ready_run_failed"
    ]
    return [
        (topics["deployment_not_ready_run_started"], {"correlation_id": cid}),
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
    "HandlerDeploymentNotReady",
    "deployment_delivery",
    "events_for",
    "load_topics",
]
