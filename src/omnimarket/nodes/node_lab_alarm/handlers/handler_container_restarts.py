# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The container-restarts condition: a lane container restarted more often than its declared bound.

The old lab alarm's second condition, ported with its rule unchanged: each service of the census lane that declares a
``restart_bound`` in the lane manifest is read once, in name order, and a restart count strictly above its own bound is an
ALARM. A container that cannot be read (absent, docker unreachable, an answer that is not ``<count> <status>``) is
INDETERMINATE and dominates: a partial read that found nothing wrong says nothing about the containers it could not reach.
A lane with no declared bound is INDETERMINATE too, never healthy.

The docker read is optional (OMN-24239): a block that declares none of ``lane_manifest``, ``docker_command`` and
``timeout_seconds`` reads the declared namespaces alone, as a CronJob in the cluster does.

With a ``kubernetes`` block in the settings, every declared namespace's containers are read as well. A container killed for
its memory limit is named at once, and one restarted more often than its declared bound is named. A namespace that cannot
be read is INDETERMINATE, never healthy. What was read and found wrong is still an ALARM when another source cannot be
read, so a memory kill is not hidden by an unreadable container; an ALARM clears no episode.
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.adapters.restart_adapters import _pod_containers
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_container_restarts import (
    EnumContainerRestartsFault,
    EnumContainerRestartsOutcome,
    ModelContainerRestartsCommand,
    ModelContainerRestartsResult,
    ModelPodContainerRead,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelContainerRestartsSettings,
    ModelPodClusterApiSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    ContainerUnreadableError,
    PodsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolContainerRestartReader,
    ProtocolPodRestartReader,
    ProtocolRestartBoundSource,
    RestartBoundsUnreadableError,
)

CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"

CONDITION = "container_restarts"

#: The termination reason Kubernetes gives a container killed for its memory limit.
_MEMORY_KILL = "OOMKilled"


class _Read(NamedTuple):
    """What one source gave: the alarm lines, the readings, why parts were not read, and the evidence text."""

    alarms: tuple[str, ...]
    readings: tuple[str, ...]
    reasons: tuple[str, ...]
    evidence: str


def load_topics(path: Path = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


class HandlerContainerRestarts:
    """Read every declared container's restart count against its own bound; unreadable dominates an alarm."""

    def __init__(
        self,
        *,
        settings: ModelContainerRestartsSettings,
        bounds: ProtocolRestartBoundSource | None,
        reader: ProtocolContainerRestartReader | None,
        pods: ProtocolPodRestartReader | None,
        delivery: ProtocolAlarmDelivery | None = None,
    ) -> None:
        if settings.docker_command and (bounds is None or reader is None):
            raise ValueError("docker read is declared but bounds or reader is missing")
        self._settings = settings
        self._bounds = bounds
        self._reader = reader
        self._delivery = delivery
        self._pods = pods

    def handle(
        self, request: ModelContainerRestartsCommand
    ) -> ModelContainerRestartsResult:
        if self._bounds is None or self._reader is None:
            if request.fault is EnumContainerRestartsFault.RESTARTS_OVER_BOUND:
                return self._drill_namespaces(request)
            return self._judge(request, tuple(self._read_namespaces()))
        try:
            bounds = self._bounds.bounds()
        except RestartBoundsUnreadableError as exc:
            docker = _Read(
                (),
                (),
                ("bounds-unreadable",),
                f"the restart bounds could not be read: {exc}",
            )
        else:
            if (
                bounds
                and request.fault is EnumContainerRestartsFault.RESTARTS_OVER_BOUND
            ):
                return self._drill(request, bounds)
            docker = self._read_docker(bounds)
        return self._judge(request, (docker, *self._read_namespaces()))

    def _judge(
        self, request: ModelContainerRestartsCommand, reads: tuple[_Read, ...]
    ) -> ModelContainerRestartsResult:
        """One verdict from every source read: an alarm, else an unread part, else OK."""
        alarms = tuple(line for read in reads for line in read.alarms)
        readings = tuple(line for read in reads for line in read.readings)
        reasons = tuple(line for read in reads for line in read.reasons)
        evidence = "; ".join(read.evidence for read in reads)
        if alarms:
            outcome = EnumContainerRestartsOutcome.ALARM
        elif reasons:
            outcome = EnumContainerRestartsOutcome.INDETERMINATE
        else:
            outcome = EnumContainerRestartsOutcome.OK
            if len(reads) == 1:
                evidence = f"{evidence}; every container is inside its declared bound"
        return self._finish(request, outcome, alarms, readings, reasons, evidence)

    def _drill(
        self, request: ModelContainerRestartsCommand, bounds: Mapping[str, int]
    ) -> ModelContainerRestartsResult:
        container = sorted(bounds)[0]
        restarts = bounds[container] + 1
        line = self._alarm_line(
            container, restarts, bounds[container], "running", "injected"
        )
        return self._finish(
            request,
            EnumContainerRestartsOutcome.ALARM,
            (line,),
            (f"{container}={restarts}/{bounds[container]} running",),
            ("injected: restarts-over-bound",),
            f"restart counts read: {container}={restarts}/{bounds[container]} running (injected)",
        )

    def _drill_namespaces(
        self, request: ModelContainerRestartsCommand
    ) -> ModelContainerRestartsResult:
        cluster = self._settings.kubernetes
        if cluster is None or not cluster.namespaces:
            raise ValueError("no declared namespace for the injected drill")
        declared = cluster.namespaces[0]
        namespace = declared.namespace
        bound = declared.restart_bound
        restarts = bound + 1
        subject = f"{namespace}/injected-pod/injected-container"
        line = (
            f"{subject}: container injected-container of pod injected-pod in namespace "
            f"{namespace} has restarted {restarts} times, past its declared bound of "
            f"{bound} (injected)"
        )
        return self._finish(
            request,
            EnumContainerRestartsOutcome.ALARM,
            (line,),
            (f"{subject}={restarts}/{bound} running",),
            ("injected: restarts-over-bound",),
            f"restart counts read: {subject}={restarts}/{bound} running (injected)",
        )

    def _read_docker(self, bounds: Mapping[str, int]) -> _Read:
        """The lane's docker containers; an unreadable one drops the alarms of the others, as the old script did."""
        if not bounds:
            return _Read(
                (),
                (),
                ("no-bounds",),
                "no container carries a declared restart bound, so nothing was "
                "checked; an empty subject list is not a healthy lane",
            )
        reader, timeout = self._reader, self._settings.timeout_seconds
        if reader is None:
            raise ValueError("the docker read is not declared")
        alarms: list[str] = []
        unreadable: list[str] = []
        readings: list[str] = []
        for container in sorted(bounds):
            bound = bounds[container]
            try:
                restarts, status = reader.read(container, timeout)
            except ContainerUnreadableError as exc:
                unreadable.append(f"{container} ({exc})")
                continue
            readings.append(f"{container}={restarts}/{bound} {status}")
            if restarts > bound:
                crash = reader.crash_line(container, timeout)
                alarms.append(
                    self._alarm_line(container, restarts, bound, status, crash)
                )
        evidence = f"restart counts read: {', '.join(readings) or 'none'}"
        if unreadable:
            return _Read(
                (),
                tuple(readings),
                tuple(f"unreadable:{line.partition(' (')[0]}" for line in unreadable),
                f"{evidence}; UNREADABLE: {'; '.join(unreadable)}",
            )
        return _Read(tuple(alarms), tuple(readings), (), evidence)

    def _read_namespaces(self) -> list[_Read]:
        """One read per declared Kubernetes namespace; none when the settings declare no cluster."""
        cluster = self._settings.kubernetes
        if cluster is None:
            return []
        reads: list[_Read] = []
        for declared in cluster.namespaces:
            namespace = declared.namespace
            try:
                if self._pods is not None:
                    containers = self._pods.read(namespace, cluster.timeout_seconds)
                elif cluster.cluster_api is not None:
                    containers = self._list_cluster_pods(
                        cluster.cluster_api, namespace, cluster.timeout_seconds
                    )
                else:
                    raise PodsUnreadableError("no pod reader is wired")
            except PodsUnreadableError as exc:
                reads.append(
                    _Read(
                        (),
                        (),
                        (f"unreadable:{namespace}",),
                        f"UNREADABLE: {namespace} ({exc})",
                    )
                )
                continue
            alarms: list[str] = []
            readings: list[str] = []
            for read in containers:
                bound = declared.container_bounds.get(
                    read.container, declared.restart_bound
                )
                subject = f"{namespace}/{read.pod}/{read.container}"
                if read.restarts or read.termination_reason:
                    readings.append(
                        f"{subject}={read.restarts}/{bound} {read.termination_reason}".rstrip()
                    )
                named = (
                    f"{subject}: container {read.container} of pod {read.pod} "
                    f"in namespace {namespace}"
                )
                if read.termination_reason == _MEMORY_KILL:
                    alarms.append(
                        f"{named} was killed for its memory limit ({_MEMORY_KILL}); "
                        f"restarted {read.restarts} times, declared bound {bound}"
                    )
                elif read.restarts > bound:
                    alarms.append(
                        f"{named} has restarted {read.restarts} times, past its declared "
                        f"bound of {bound}; last termination "
                        f"{read.termination_reason or 'none recorded'}"
                    )
            reads.append(
                _Read(
                    tuple(alarms),
                    tuple(readings),
                    (),
                    f"{namespace}: {len(containers)} containers read",
                )
            )
        return reads

    @staticmethod
    def _list_cluster_pods(
        api: ModelPodClusterApiSettings, namespace: str, timeout: float
    ) -> tuple[ModelPodContainerRead, ...]:
        """GET the namespace's pods with the mounted credential (OMN-24239).

        The response body is never echoed, because a pod document carries container settings.
        """
        try:
            credential = Path(api.token_path).read_text(encoding="utf-8").strip()
            call = urllib.request.Request(
                f"{api.url.rstrip('/')}/api/v1/namespaces/{namespace}/pods",
                headers={"Authorization": f"Bearer {credential}"},
            )
            context = (
                ssl.create_default_context(cafile=api.ca_path)
                if call.type == "https"
                else None
            )
            with (
                urllib.request.urlopen(  # no-contract-check: adapter boundary; the cluster API url is injected by the overlay
                    call, timeout=timeout, context=context
                ) as response
            ):
                payload = json.loads(response.read())
            containers = _pod_containers(payload)
        except (OSError, http.client.HTTPException) as exc:
            raise PodsUnreadableError(
                f"cluster API pods of {namespace} could not be read ({type(exc).__name__})"
            ) from None
        except (ValueError, KeyError, TypeError, AttributeError):
            raise PodsUnreadableError(
                f"cluster API pods of {namespace} are not a pod list"
            ) from None
        if not containers:
            raise PodsUnreadableError(
                f"cluster API pods of {namespace} read no container"
            )
        return containers

    @staticmethod
    def _alarm_line(
        container: str, restarts: int, bound: int, status: str, crash: str
    ) -> str:
        return (
            f"{container}: container {container} has restarted {restarts} times, "
            f"past its declared bound of {bound}; status {status}; "
            f"crash: {crash or 'none found'}"
        )

    def _finish(
        self,
        request: ModelContainerRestartsCommand,
        outcome: EnumContainerRestartsOutcome,
        alarms: tuple[str, ...],
        readings: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelContainerRestartsResult:
        failure = ""
        if outcome is EnumContainerRestartsOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumContainerRestartsOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelContainerRestartsResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            fault=request.fault,
            census_lane=self._settings.census_lane,
            alarms=alarms,
            readings=readings,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self,
        request: ModelContainerRestartsCommand,
        result: ModelContainerRestartsResult,
    ) -> ModelContainerRestartsResult:
        """Hand the verdict to the alarm delivery; a probe and a drill never deliver.

        An INDETERMINATE or OK verdict is handed over too, as HandlerBrokerLag does: an OK is what
        clears an episode that an alarm opened. A delivery that fails or cannot run is named in the
        result's failure, so the run ends as an alarm meanwhile.
        """
        if (
            self._delivery is None
            or not request.write
            or request.fault is not EnumContainerRestartsFault.NONE
        ):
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
        result: ModelContainerRestartsResult, entries: tuple[str, ...], failure: str
    ) -> ModelContainerRestartsResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelContainerRestartsResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    chain: list[tuple[str, dict[str, object]]] = [
        (topics["container_restarts_run_started"], {"correlation_id": cid})
    ]
    final = topics[
        "container_restarts_run_completed"
        if result.outcome is EnumContainerRestartsOutcome.OK
        else "container_restarts_run_failed"
    ]
    chain.append(
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "fault": result.fault.value,
                "census_lane": result.census_lane,
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        )
    )
    return chain


__all__ = [
    "CONDITION",
    "HandlerContainerRestarts",
    "events_for",
    "load_topics",
]
