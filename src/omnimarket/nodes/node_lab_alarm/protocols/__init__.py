# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_lab_alarm: the manifest, the broker's lag and the previous sample."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from types import TracebackType
from typing import Any, Protocol

from omnibase_infra.nodes.node_dlq_depth_monitor_effect.models.model_dlq_depth_monitor_request import (
    ModelDlqDepthMonitorRequest,
)
from omnibase_infra.nodes.node_dlq_depth_monitor_effect.models.model_dlq_depth_monitor_result import (
    ModelDlqDepthMonitorResult,
)
from omnibase_infra.protocols.protocol_dlq_admin_transport import (
    ProtocolDlqAdminTransport,
)

from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.models.model_host_down import (
    ModelHostDownReading,
    ModelHostDownRequest,
)
from omnimarket.models.model_repo_write_io import ModelRepoWriteRunner
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    ModelWorkLedgerLateWriter,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_container_restarts import (
    ModelPodContainerRead,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    ModelDbPrimaryReading,
    ModelDbStandbySettings,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_chain_canary import (
    ModelCanaryRun,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    ModelTopicConsumers,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    ModelDelegationPickupPage,
    ModelDelegationReceiptReading,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_effects_held import (
    ModelEffectsGroupReading,
    ModelEscalationBrief,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_firing_alerts import (
    ModelAlertRulesReading,
    ModelAlertRulesRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_house_route_drift import (
    ModelHouseRoute,
    ModelLadderRung,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_idle_runner import (
    ModelQueuedJobsReading,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_node_unreachable import (
    ModelKubeletRead,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_onex_dev_image_stale import (
    ModelDevImageReadings,
)


class RolloutPodsUnreadableError(Exception):
    """The cluster's pods could not be read; the message names the cause."""


class ProtocolRolloutPodReader(Protocol):
    def read_pods(self, kubectl_command: Sequence[str], timeout: float) -> str:
        """``kubectl get pods --all-namespaces -o json``, or raise RolloutPodsUnreadableError."""
        ...


class AlertRulesUnreadableError(Exception):
    """The Prometheus alerting rules could not be read; the message names the cause."""


class ProtocolAlertRuleReader(Protocol):
    def handle(self, request: ModelAlertRulesRequest) -> ModelAlertRulesReading:
        """Every alerting rule with its firing series, or raise AlertRulesUnreadableError."""
        ...


class ManifestUnreadableError(Exception):
    """The runtime's served manifest could not be read; the message names the cause."""


class ManifestUnreachableError(ManifestUnreadableError):
    """The manifest endpoint did not answer (refused, reset, timed out); no body was read.

    Distinct from a body that arrived and was refused: an unreachable endpoint says nothing about lag,
    and during a dev redeploy it is expected for the minutes the runtime takes to come up.
    """


class GroupNeverCommittedError(Exception):
    """The group holds no committed offset on any partition."""


class GroupUnreadableError(Exception):
    """The group's lag could not be read (refused, broker down); the message names the type."""


class RunRecordUnwritableError(Exception):
    """The run record could not be appended; the message names the type of the failure, never its text."""


class ProtocolManifestSource(Protocol):
    def read(self) -> Mapping[str, Any]:
        """The running image's auto-wiring manifest, or raise ManifestUnreadableError."""
        ...


class ProtocolManifestCache(Protocol):
    def load(self) -> tuple[Mapping[str, Any], datetime] | None:
        """The last good manifest (the contracts the declared nodes need) and when it was fetched, or None."""
        ...

    def save(self, manifest: Mapping[str, Any], fetched_at: datetime) -> None: ...


class ProtocolGroupLagReader(Protocol):
    def total_lag(self, group: str) -> int:
        """Committed offsets against end offsets, summed; or raise one of the two errors above."""
        ...


class ProtocolSampleStore(Protocol):
    def load(self) -> dict[str, int] | None:
        """The previous sample, or None when there is none."""
        ...

    def save(self, sample: Mapping[str, int]) -> None: ...


class ProtocolGrowthStreakStore(Protocol):
    def load(self) -> dict[str, int]:
        """Each group's count of consecutive growth samples, empty when there is none."""
        ...

    def save(self, streaks: Mapping[str, int]) -> None: ...


class ProtocolRunRecordStore(Protocol):
    def append(self, record: Mapping[str, Any]) -> None:
        """Add one finished run to the record the floor reads, or raise RunRecordUnwritableError."""


class TopicConsumersUnreadableError(Exception):
    """The broker's consumer groups could not be read whole."""


class ProtocolTopicConsumerReader(Protocol):
    def read(self, topic: str, owner: str) -> ModelTopicConsumers:
        """How many groups are listed, and the owner's groups on the topic with their members, or raise TopicConsumersUnreadableError."""
        ...


class DelegationReceiptsUnreadableError(Exception):
    """The delegation runs directory could not be listed; the message names it and the cause's type."""


class ProtocolDelegationReceiptSource(Protocol):
    def recent(self, since: float) -> Sequence[ModelDelegationReceiptReading]:
        """The receipts modified at or after ``since`` (epoch seconds), or raise DelegationReceiptsUnreadableError."""


class DelegationPickupUnreadableError(Exception):
    """The delegation runs of the window could not be read; the message names only the kind of failure."""


class ProtocolDelegationPickupSource(Protocol):
    def read(self, since: datetime) -> ModelDelegationPickupPage:
        """The newest delegation runs of every machine, back to ``since`` where one page reaches, or raise."""


class EffectsGroupReadError(Exception):
    """The effects consumer groups could not be listed; the message names only the cause's type."""


class LaneDispatchError(Exception):
    """The lane that owns an alarm could not be started; the message names why."""


class ProtocolEffectsGroupReader(Protocol):
    def read(self) -> tuple[ModelEffectsGroupReading, ...]:
        """Every group matching the declared prefix and suffix, with its state and live member count, or raise EffectsGroupReadError."""
        ...


class ProtocolHeldStateStore(Protocol):
    def load(self) -> dict[str, str]:
        """The effects-held episode state (``held_since``, ``escalated_at``), empty when there is none."""
        ...

    def save(self, state: Mapping[str, str]) -> None: ...


class ProtocolLaneDispatcher(Protocol):
    def dispatch(self, brief: ModelEscalationBrief) -> None:
        """Start one lane for the brief, or raise LaneDispatchError."""
        ...


class ListenerUnresolvableError(Exception):
    """The address's name cannot be resolved: the alarm host's fault, not evidence about the broker."""


class ListenerRefusedError(Exception):
    """The address refused, timed out, closed before answering, or answered with a foreign correlation id."""


class ProtocolListenerProbe(Protocol):
    def probe(self, host: str, port: int, timeout: float) -> None:
        """Return when ``host:port`` answers a Kafka ApiVersions request, or raise one of the two errors above."""
        ...


class HeartbeatUnreadableError(Exception):
    """The deploy agent's heartbeat document could not be read: no answer, not HTTP 200, or not a JSON object."""


class ProtocolHeartbeatSource(Protocol):
    def read(self) -> Mapping[str, Any]:
        """The agent's heartbeat document; raises HeartbeatUnreadableError when it cannot be read."""
        ...


class UnitStateUnreadableError(Exception):
    """The unit's USER-scope state could not be read; the message names what failed."""


class ProtocolUnitStateSource(Protocol):
    def read(self) -> tuple[str, str]:
        """The unit's (LoadState, ActiveState) in USER scope; raises UnitStateUnreadableError."""
        ...


class DevImageSourceUnreadableError(Exception):
    """One of the dev image reads (workloads, registry, merge) failed or came back empty; ``source`` names which."""

    def __init__(self, source: str, detail: str) -> None:
        super().__init__(f"{source}: {detail}")
        self.source = source
        self.detail = detail


class HygieneSourceUnreadableError(Exception):
    """A host's hygiene evidence could not be read; ``host`` names the host, ``detail`` the cause."""

    def __init__(self, host: str, detail: str) -> None:
        super().__init__(f"{host}: {detail}")
        self.host = host
        self.detail = detail


class ProtocolHygieneLastRunSource(Protocol):
    def read(self, host: str) -> tuple[bool, int, int]:
        """Read one host's evidence file mtime and the host clock; returns (missing, mtime, host_now).

        When *missing* is True the evidence file does not exist and mtime is 0.
        Raises HygieneSourceUnreadableError when the host cannot be reached.
        """
        ...


class ProtocolDevImageSource(Protocol):
    def read(self) -> ModelDevImageReadings:
        """The running workloads, the registry tags and the newest merge time; raises DevImageSourceUnreadableError."""
        ...


class RunnersUnreadableError(Exception):
    """The registered runners could not be listed: the write node did not answer or refused."""


class QueuedJobsUnreadableError(Exception):
    """A repository's queued jobs could not be read through the gateway."""


class ProtocolRunnerReader(Protocol):
    def read(self, repository: str) -> tuple[ModelRepoWriteRunner, ...]:
        """Every runner of the repository's organization; raises RunnersUnreadableError."""
        ...


class ProtocolQueuedJobReader(Protocol):
    def read(self, repository: str) -> ModelQueuedJobsReading:
        """The queued jobs of one repository; raises QueuedJobsUnreadableError."""
        ...


class CanaryRunsUnreadableError(Exception):
    """The canary workflow's runs could not be read: the gateway did not answer or answered something untyped."""


class ProtocolCanaryRunSource(Protocol):
    def read(self) -> tuple[ModelCanaryRun, ...]:
        """The newest runs of the canary workflow; raises CanaryRunsUnreadableError when they cannot be read."""
        ...


class ProtocolLabHostRow(Protocol):
    """One row of the lab host table, as far as the host-down condition reads it."""

    @property
    def name(self) -> str: ...

    @property
    def target(self) -> str: ...

    @property
    def available(self) -> bool: ...


class ProtocolLabHostTable(Protocol):
    @property
    def hosts(self) -> Sequence[ProtocolLabHostRow]: ...


class ProtocolHostDownCompute(Protocol):
    def handle(self, request: ModelHostDownRequest) -> ModelHostDownReading:
        """Each observed host's state under the down rule."""
        ...


class ProjectionUnreadableError(Exception):
    """The projection's newest row could not be read."""


class ProtocolProjectionNewestReader(Protocol):
    def newest(self, since: datetime) -> datetime | None:
        """The newest row_ts at or after ``since``, None when there is none; raises ProjectionUnreadableError."""
        ...

    def late_writers(
        self, since: datetime, over_seconds: float
    ) -> tuple[ModelWorkLedgerLateWriter, ...]:
        """Per writer, the rows stored since ``since`` more than ``over_seconds`` after their own stamp;
        raises ProjectionUnreadableError."""
        ...


class HandoffRowsUnreadableError(Exception):
    """The ledger rows the handoff-refusal condition reads could not be read whole."""


class OpenPrsUnreadableError(Exception):
    """A repository's open pull requests could not be listed whole."""


class ProtocolHandoffRowReader(Protocol):
    def read(self, since: datetime) -> tuple[str, ...]:
        """The first line of every MSG, ACK and CLAIM row since ``since``; raises HandoffRowsUnreadableError."""
        ...


class ProtocolOpenPrReader(Protocol):
    def open_numbers(self, repository: str) -> frozenset[int]:
        """The open pull request numbers of ``owner/name``; raises OpenPrsUnreadableError."""
        ...


class ContainerUnreadableError(Exception):
    """Docker could not answer, the container is absent, or the answer is not ``<int> <status>``."""


class RestartBoundsUnreadableError(Exception):
    """The lane manifest is missing or unparsable, the lane is unknown, a restart bound is invalid, or the lane declares none."""


class ProtocolRestartBoundSource(Protocol):
    def bounds(self) -> dict[str, int]:
        """Each declared container's restart bound, keyed by container name, or raise RestartBoundsUnreadableError."""
        ...


class ProtocolContainerRestartReader(Protocol):
    def read(self, container: str, timeout: float) -> tuple[int, str]:
        """The container's restart count and status, or raise ContainerUnreadableError."""
        ...

    def crash_line(self, container: str, timeout: float) -> str:
        """The last crash line in the container's logs (a fault, abort or assert), or an empty string when none is found."""
        ...


class PodsUnreadableError(Exception):
    """kubectl could not read a namespace's pods, or its answer is not a pod list with containers."""


class ProtocolPodRestartReader(Protocol):
    def read(self, namespace: str, timeout: float) -> tuple[ModelPodContainerRead, ...]:
        """Every container of the namespace's pods, or raise PodsUnreadableError; never an empty tuple."""


class JobsUnreadableError(Exception):
    """The cluster could not answer for a namespace, or the answer is not a Kubernetes Job list."""


class NotReadyBoundUnreadableError(Exception):
    """The settings store gave no bound for the deployment-not-ready condition; the message names the key."""


class ProtocolDeploymentReader(Protocol):
    def read_deployments(self, namespace: str, timeout: float) -> str:
        """The namespace's Deployments as one ``kubectl get deployments -o json`` document, or raise JobsUnreadableError."""
        ...


class ProtocolJobReader(Protocol):
    def read(self, namespace: str, timeout: float) -> str:
        """The namespace's Jobs as one ``kubectl get jobs -o json`` document, or raise JobsUnreadableError."""
        ...

    def read_cronjob(self, namespace: str, cronjob: str, timeout: float) -> str:
        """One CronJob as ``kubectl get cronjob -o json``; empty when it does not exist, or raise JobsUnreadableError."""
        ...

    def read_namespaces(self, timeout: float) -> str:
        """The cluster's namespaces as ``kubectl get namespaces -o json``, or raise JobsUnreadableError."""
        ...

    def read_workloads(self, namespace: str, timeout: float) -> str:
        """The namespace's Deployments, StatefulSets and DaemonSets as one JSON list, or raise JobsUnreadableError."""
        ...


class ProtocolDlqDepthTransport(ProtocolDlqAdminTransport, Protocol):
    """The dead-letter monitor's read-only transport, opened and closed around one read."""

    async def __aenter__(self) -> ProtocolDlqDepthTransport: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...


class ProtocolDlqDepthMonitor(Protocol):
    async def handle(
        self, request: ModelDlqDepthMonitorRequest
    ) -> ModelDlqDepthMonitorResult:
        """Count the arrivals and judge every dead-letter topic of the transport."""
        ...


class K3sDatastoreUnreadableError(Exception):
    """The server's journal or database size could not be read; the message names the cause."""


class ProtocolK3sDatastoreReader(Protocol):
    def read_compaction_journal(self, window_seconds: float, timeout: float) -> str:
        """The compaction lines of the server's journal inside the window, or raise K3sDatastoreUnreadableError."""
        ...

    def unit_logged(self, window_seconds: float, timeout: float) -> bool:
        """Whether the server's unit wrote anything inside the window, or raise K3sDatastoreUnreadableError."""
        ...

    def read_database_bytes(self, timeout: float) -> int:
        """The size of the database file, or raise K3sDatastoreUnreadableError."""
        ...


class NodeKubeletUnreadableError(Exception):
    """The node list or a kubelet read could not be made; the message names the cause."""


class ProtocolNodeKubeletReader(Protocol):
    def read_nodes(self, kubectl_command: Sequence[str], timeout: float) -> str:
        """``kubectl get nodes -o json``, or raise NodeKubeletUnreadableError."""
        ...

    def read_kubelet_health(
        self, kubectl_command: Sequence[str], node: str, timeout: float
    ) -> ModelKubeletRead:
        """One node's kubelet health path through the API server, or raise NodeKubeletUnreadableError."""
        ...


class HouseRouteRowsUnreadableError(Exception):
    """The house routing rows could not be read, or the answer is not a list of rows."""


class RouteLadderUnreadableError(Exception):
    """The delegation routing overlay could not be read."""


class ServedModelsUnreadableError(Exception):
    """A model server did not answer with the models it serves."""


class ProtocolHouseRouteRowReader(Protocol):
    def read(self) -> tuple[ModelHouseRoute, ...]:
        """The house rows of the routing overlay table, or raise HouseRouteRowsUnreadableError."""
        ...


class ProtocolRouteLadderReader(Protocol):
    def read(self) -> tuple[ModelLadderRung, ...]:
        """The delegation ladder's addresses and declared models, or raise RouteLadderUnreadableError."""
        ...


class ProtocolServedModelReader(Protocol):
    def read(self, base_url: str, timeout: float) -> tuple[str, ...]:
        """The model ids served at ``base_url``, or raise ServedModelsUnreadableError."""
        ...


class DbStandbyUnreadableError(RuntimeError):
    """The db-standby settings or the primary could not be read."""


class ProtocolDbStandbySettingsSource(Protocol):
    def read(self) -> ModelDbStandbySettings:
        """The login and limits; raise DbStandbyUnreadableError when they cannot be read."""


class ProtocolDbPrimaryReader(Protocol):
    def read(self, settings: ModelDbStandbySettings) -> ModelDbPrimaryReading:
        """One reading of the primary; raise DbStandbyUnreadableError when it cannot be read."""


class ProtocolAlarmDelivery(Protocol):
    def handle(
        self, request: ModelLabAlarmDeliveryRequest
    ) -> ModelLabAlarmDeliveryResult:
        """Deliver the alarms one condition read (node_lab_alarm_deliver_effect), or raise ValueError or OSError."""
        ...


class ProtocolDigestStore(Protocol):
    def load(self) -> dict[str, Any]:
        """The held digest days (``pending``, ``sent``), empty when there is none; raises ValueError or OSError."""
        ...

    def save(self, state: Mapping[str, Any]) -> None: ...


class ProtocolCaptureQueueDepth(Protocol):
    def queued(self) -> int | None:
        """Records queued in the hook capture journal now; None when the journal cannot be listed (never a guessed 0)."""
        ...


class CensusUnreadableError(Exception):
    """The census snapshot could not be read: no file, the command failed or timed out, or the text is not JSON."""


class ProtocolCensusSource(Protocol):
    def read(self) -> Mapping[str, Any]:
        """The lane census snapshot document; raises CensusUnreadableError when it cannot be read."""
        ...


class ShaUnresolvedError(Exception):
    """No surface answered the sha the lane runs."""


class ProtocolDeliveredShaSource(Protocol):
    def read(self) -> tuple[str, str]:
        """The sha the lane runs and the surface that answered; raises ShaUnresolvedError."""
        ...


class ReceiptSurfaceUnreadableError(Exception):
    """The receipt surface could not be read: the gateway did not answer or answered something untyped."""


class ReceiptAbsentError(Exception):
    """The surface answered and holds no unexpired receipt for the sha."""


class ReceiptMalformedError(Exception):
    """A receipt was found and cannot be trusted: not a zip, not exactly one receipt.json, not JSON."""


class ProtocolLabPassReceiptSource(Protocol):
    def read(self, sha: str) -> Mapping[str, Any]:
        """The receipt's JSON object for exactly this sha; raises ReceiptSurfaceUnreadableError, ReceiptAbsentError or ReceiptMalformedError."""
        ...


class RunRecordUnreadableError(Exception):
    """A watched run-record file exists and cannot be read."""


class ProtocolRunRecordReader(Protocol):
    def recent_outcomes(self, condition: str, count: int) -> tuple[str, ...]:
        """The outcomes of the newest ``count`` runs of the condition, newest first, fewer when fewer exist; raises RunRecordUnreadableError."""
        ...


__all__ = [
    "AlertRulesUnreadableError",
    "CanaryRunsUnreadableError",
    "CensusUnreadableError",
    "ContainerUnreadableError",
    "DbStandbyUnreadableError",
    "DevImageSourceUnreadableError",
    "EffectsGroupReadError",
    "GroupNeverCommittedError",
    "GroupUnreadableError",
    "HandoffRowsUnreadableError",
    "HeartbeatUnreadableError",
    "HouseRouteRowsUnreadableError",
    "HygieneSourceUnreadableError",
    "JobsUnreadableError",
    "K3sDatastoreUnreadableError",
    "LaneDispatchError",
    "ListenerRefusedError",
    "ListenerUnresolvableError",
    "ManifestUnreachableError",
    "ManifestUnreadableError",
    "NodeKubeletUnreadableError",
    "NotReadyBoundUnreadableError",
    "OpenPrsUnreadableError",
    "PodsUnreadableError",
    "ProjectionUnreadableError",
    "ProtocolAlarmDelivery",
    "ProtocolAlertRuleReader",
    "ProtocolCanaryRunSource",
    "ProtocolCaptureQueueDepth",
    "ProtocolCensusSource",
    "ProtocolContainerRestartReader",
    "ProtocolDbPrimaryReader",
    "ProtocolDbStandbySettingsSource",
    "ProtocolDeliveredShaSource",
    "ProtocolDeploymentReader",
    "ProtocolDevImageSource",
    "ProtocolDigestStore",
    "ProtocolDlqDepthMonitor",
    "ProtocolDlqDepthTransport",
    "ProtocolEffectsGroupReader",
    "ProtocolGroupLagReader",
    "ProtocolGrowthStreakStore",
    "ProtocolHandoffRowReader",
    "ProtocolHeartbeatSource",
    "ProtocolHeldStateStore",
    "ProtocolHostDownCompute",
    "ProtocolHouseRouteRowReader",
    "ProtocolHygieneLastRunSource",
    "ProtocolJobReader",
    "ProtocolK3sDatastoreReader",
    "ProtocolLabHostRow",
    "ProtocolLabHostTable",
    "ProtocolLabPassReceiptSource",
    "ProtocolLaneDispatcher",
    "ProtocolListenerProbe",
    "ProtocolManifestCache",
    "ProtocolManifestSource",
    "ProtocolNodeKubeletReader",
    "ProtocolOpenPrReader",
    "ProtocolPodRestartReader",
    "ProtocolProjectionNewestReader",
    "ProtocolQueuedJobReader",
    "ProtocolRestartBoundSource",
    "ProtocolRolloutPodReader",
    "ProtocolRouteLadderReader",
    "ProtocolRunRecordReader",
    "ProtocolRunRecordStore",
    "ProtocolRunnerReader",
    "ProtocolSampleStore",
    "ProtocolServedModelReader",
    "ProtocolTopicConsumerReader",
    "ProtocolUnitStateSource",
    "QueuedJobsUnreadableError",
    "ReceiptAbsentError",
    "ReceiptMalformedError",
    "ReceiptSurfaceUnreadableError",
    "RestartBoundsUnreadableError",
    "RolloutPodsUnreadableError",
    "RouteLadderUnreadableError",
    "RunRecordUnreadableError",
    "RunRecordUnwritableError",
    "RunnersUnreadableError",
    "ServedModelsUnreadableError",
    "ShaUnresolvedError",
    "TopicConsumersUnreadableError",
    "UnitStateUnreadableError",
]
