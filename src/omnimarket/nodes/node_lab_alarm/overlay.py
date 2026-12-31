# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_lab_alarm: every setting of the broker lag, effects-held and broker-listener conditions.

Found at ``<root>/node_lab_alarm/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``.
The package ships ``overlay.example.yaml`` (the in-memory backend, synthetic values). Nothing here has
a default: an absent key refuses the load and names it, with one exception: ``effects_held`` is the
block of the effects-held verbs only, so an overlay that lacks it still loads and the broker lag read
(the verb the schedule runs) keeps reporting; the effects-held verbs refuse it themselves (OMN-23340).
``broker_listener`` is the same: the block of the broker-listener verbs only, and those verbs refuse
it themselves, and so is ``dev_tag_heartbeat``, ``lane_census``, ``lab_pass_receipt``,
``stale_indeterminate`` and ``verdict_record`` (OMN-24425): each is the block of its own verbs.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.models.model_github_gateway_io import (
    MAX_ARTIFACT_MAX_BYTES,
    MAX_LIST_LIMIT,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_db_standby import (
    ModelDbStandbySettings,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_deployment_not_ready import (
    ModelDeploymentNotReadyBound,
)

NODE_NAME = "node_lab_alarm"


#: Whether each backend reads a broker address from the overlay.
_TAKES_BOOTSTRAP_SERVERS = {"inmemory": False, "runtime": False, "runtime_admin": True}


class ModelAlarmBackend(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``inmemory`` reads fixtures; ``runtime`` reads the lane's manifest URL and broker;
    #: ``runtime_admin`` reads committed and end offsets with the admin client only against the
    #: overlay's ``bootstrap_servers`` (no credential, no consumer, no group joined).
    backend: Literal["inmemory", "runtime", "runtime_admin"]
    #: The bus lane whose broker address and stored login the runtime backend resolves.
    lane: str = Field(min_length=1)
    #: The broker address the ``runtime_admin`` backend reads; the other backends take none.
    bootstrap_servers: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _admin_backend_declares_its_broker(self) -> ModelAlarmBackend:
        declared = self.bootstrap_servers is not None
        if _TAKES_BOOTSTRAP_SERVERS[self.backend] != declared:
            raise ValueError(
                "bootstrap_servers is required by backend runtime_admin and by no other"
            )
        return self


class ModelDeclaredNode(BaseModel):
    """One node whose runtime consumer groups the condition watches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    package: str = Field(min_length=1)
    node: str = Field(min_length=1)


class ModelGroupDerivation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The two segments no contract declares.
    env: str = Field(min_length=1)
    instance: str = Field(min_length=1)
    nodes: tuple[ModelDeclaredNode, ...] = Field(min_length=1)


class ModelManifestResilience(BaseModel):
    """How the alarm treats a manifest endpoint that does not answer (it is down while dev redeploys).

    Retries and the last-good fallback never touch the lag rule or any lag bound: the broker is still
    read for every group, the fallback only supplies the group names, and its age is named in the result.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Fetch attempts per run, the first included.
    attempts: int = Field(ge=1)
    retry_delay_seconds: float = Field(ge=0)
    #: The oldest last-good manifest the run may take its group names from; older reads INDETERMINATE.
    max_stale_seconds: int = Field(ge=1)
    #: Where the last good manifest (only the declared nodes' contracts) is kept.
    cache_path: str = Field(min_length=1)


class ModelManifestSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)
    #: Absent means one attempt and no fallback (the behaviour before OMN-22874); declare it to turn both on.
    resilience: ModelManifestResilience | None = None


class ModelLagGrowthRule(BaseModel):
    """When growth is an alarm: a rebalance after a dev redeploy grows a group for a run or two, a stuck group keeps growing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Messages a group must grow by between two samples for that sample to count as growth.
    min_growth: int = Field(ge=1)
    #: Consecutive samples that count as growth before the group alarms.
    persist_runs: int = Field(ge=1)
    #: Where each group's count of consecutive growth samples is kept between ticks.
    streak_path: str = Field(min_length=1)


class ModelLagCeiling(BaseModel):
    """A bound on a group's lag as a state, with the owner who answers for it (OMN-26609).

    The growth rule never alarms on a lag that holds or drains, so a backlog of requests whose callers gave
    up passes as long as it shrinks. A ceiling alarms on any watched group whose lag is above ``max_lag``,
    at once and without a previous sample, and names ``owner`` in the alarm.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Lag above this many messages, on any watched group, alarms.
    max_lag: int = Field(ge=1)
    #: Who answers for the bound; the alarm line carries it.
    owner: str = Field(min_length=1)


class ModelLagSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_seconds: float = Field(gt=0)
    #: Where the previous sample is kept between ticks.
    state_path: str = Field(min_length=1)
    #: Where each finished run is appended, in the shape the floor's broker lag source reads.
    record_path: str = Field(min_length=1)
    #: The condition name the run record carries, the one the floor's overlay lists for the broker.
    record_condition: str = Field(min_length=1)
    #: Absent means the rule before OMN-19998: any growth between two samples alarms at once. Declare it to turn the persistence on.
    growth: ModelLagGrowthRule | None = None
    #: The lag bar, required with no default (OMN-23992): an overlay that does not name it refuses the load.
    ceiling: ModelLagCeiling


class ModelLabAlarmScheduleHost(BaseModel):
    """A host that runs the broker lag read on the schedule."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    scheduler: Literal["systemd-user", "launchd"]
    #: The venv whose interpreter runs the unit, relative to the registry root. A kept tree, never a worktree.
    venv: str = Field(min_length=1)
    #: Environment the host's unit carries; ``$OMNI_HOME`` and ``$HOME`` are filled in at install.
    environment: dict[str, str]


class ModelLabAlarmSchedule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_name: str = Field(min_length=1)
    launchd_label: str = Field(min_length=1)
    #: Relative to the registry root: the unit's log directory.
    state_directory: str = Field(min_length=1)
    #: Seconds between two runs. The floor reads the record no older than its own bound, so keep it well under.
    interval_seconds: int = Field(ge=60)
    timeout_seconds: int = Field(ge=1)
    hosts: tuple[ModelLabAlarmScheduleHost, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_hosts(self) -> ModelLabAlarmSchedule:
        names = [host.name for host in self.hosts]
        if len(names) != len(set(names)):
            raise ValueError("a schedule host is declared twice")
        return self

    def host(self, name: str) -> ModelLabAlarmScheduleHost | None:
        return next((host for host in self.hosts if host.name == name), None)


#: The conditions that run on a schedule of their own, by the verb the unit runs.
SCHEDULABLE_VERBS = (
    "dev-tag-heartbeat",
    "dev-image-stale",
    "delegation-chain-canary",
    "work-ledger-projection-stale",
    "lane-drift",
    "container-unhealthy",
    "container-restarts",
    "failed-jobs",
    "firing-alerts",
    "db-standby",
    "k3s-datastore",
    "node-unreachable",
    "rollout-no-room",
    "deployment-not-ready",
    "host-down",
    "handoff-refusal-unanswered",
    "house-route-drift",
    "idle-runner-waiting-job",
    "lab-pass-receipt",
    "stale-indeterminate",
    "alarm-digest",
    "hygiene-last-run-stale",
    "delegation-queue-wait",
)


class ModelEscalationSettings(BaseModel):
    """The lane an alarm that names no owner starts: the dispatch command and what it is told."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: argv of the lane dispatcher; the brief file, lane name, model and ticket are appended.
    command: tuple[str, ...] = Field(min_length=1)
    model: str = Field(min_length=1)
    ticket: str = Field(pattern=r"^OMN-\d+$")
    #: A dispatcher still running after this many seconds has started its lane.
    settle_seconds: float = Field(gt=0)
    #: Where the briefs and dispatch logs are kept.
    brief_dir: str = Field(min_length=1)


class ModelPodRestartNamespace(BaseModel):
    """One lab Kubernetes namespace and the restart bounds of its containers (OMN-23934); no bound is assumed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    #: A container of this namespace restarted more often than this is an ALARM.
    restart_bound: int = Field(ge=0)
    #: Bounds by container name that replace ``restart_bound`` for that container.
    container_bounds: dict[str, int] = Field(default_factory=dict)


class ModelPodClusterApiSettings(BaseModel):
    """The cluster API pods are listed from, with a mounted service account credential file (OMN-24239)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    token_path: str = Field(min_length=1)
    #: The CA bundle that signs the API's certificate; absent, the system store is used.
    ca_path: str | None = None


class ModelPodRestartSettings(BaseModel):
    """The Kubernetes half of the container-restarts condition: which namespaces, reached how (OMN-23934)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespaces: tuple[ModelPodRestartNamespace, ...] = Field(min_length=1)
    #: The argv prefix that reaches kubectl where the lab cluster is. Its identity needs ``get`` and ``list`` on ``pods``.
    kubectl_command: tuple[str, ...] = Field(default=(), min_length=1)
    #: The cluster API read instead of kubectl; exactly one of the two is declared.
    cluster_api: ModelPodClusterApiSettings | None = None
    #: The bound on one ``kubectl get pods`` or cluster API read.
    timeout_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def _exactly_one_pod_source(self) -> ModelPodRestartSettings:
        if bool(self.kubectl_command) == (self.cluster_api is not None):
            raise ValueError("declare exactly one of kubectl_command or cluster_api")
        return self


class ModelContainerRestartsSettings(BaseModel):
    """The container-restarts condition (OMN-23934): which lane's containers, whose bounds, reached how."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The lane manifest holding each container's ``restart_bound``; may name ``${ONEX_WORKSPACE_CONFIG_ROOT}``. Declared together with ``docker_command`` and ``timeout_seconds``, or none of the three.
    lane_manifest: str = Field(default="", min_length=1)
    #: The manifest lane whose services are read.
    census_lane: str = Field(min_length=1)
    #: The argv prefix that reaches docker on the lane's host. Declared together with ``lane_manifest`` and ``timeout_seconds``, or none of the three.
    docker_command: tuple[str, ...] = Field(default=(), min_length=1)
    #: The bound on one ``docker inspect``, held here as data. Declared together with ``lane_manifest`` and ``docker_command``, or none of the three.
    timeout_seconds: float = Field(default=0.0, gt=0)
    #: Absent, no cluster is read; when the docker read is absent, kubernetes must be set.
    kubernetes: ModelPodRestartSettings | None = None

    @model_validator(mode="after")
    def _docker_together_or_none(self) -> ModelContainerRestartsSettings:
        declared = (
            bool(self.lane_manifest),
            bool(self.docker_command),
            bool(self.timeout_seconds),
        )
        if any(declared) and not all(declared):
            raise ValueError(
                "declare lane_manifest, docker_command and timeout_seconds together, or none of them"
            )
        if not any(declared) and self.kubernetes is None:
            raise ValueError(
                "kubernetes must be set when the docker read is not declared"
            )
        return self


class ModelRequiredSuccess(BaseModel):
    """A CronJob that must keep succeeding, such as a backup (OMN-28167), and how old its last success may be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    cronjob: str = Field(min_length=1)
    #: A newest successful run older than this, or none at all, is an ALARM.
    max_age_seconds: float = Field(gt=0)


class ModelBackupCoverageEntry(BaseModel):
    """What covers one database (OMN-28167): a required backup job, or a named exemption with its reason."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    #: ``<namespace>/<workload>``, or the name of one of the declared outside databases.
    database: str = Field(min_length=1)
    #: ``<namespace>/<cronjob>`` of an entry of required_successes.
    job: str = ""
    #: Why this database needs no backup job.
    exempt_reason: str = ""

    @model_validator(mode="after")
    def _job_or_reason(self) -> ModelBackupCoverageEntry:
        if bool(self.job) == bool(self.exempt_reason):
            raise ValueError(
                f"{self.database}: declare exactly one of job or exempt_reason"
            )
        return self


class ModelBackupCoverageSettings(BaseModel):
    """Which databases must be covered by a backup (OMN-28167); none is assumed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Every database workload running in these namespaces must have a coverage entry.
    namespaces: tuple[str, ...] = Field(min_length=1)
    #: Databases that are no workload of those namespaces; each must have a coverage entry too.
    outside_databases: tuple[str, ...] = ()
    coverage: tuple[ModelBackupCoverageEntry, ...] = ()


class ModelFailedJobsSettings(BaseModel):
    """The failed-jobs condition (OMN-28033): which lab Kubernetes namespaces, reached how, and how far back a failure counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The namespaces whose Jobs are read; none is assumed.
    namespaces: tuple[str, ...] = Field(min_length=1)
    #: The argv prefix that reaches kubectl on the lab cluster's server host.
    kubectl_command: tuple[str, ...] = Field(min_length=1)
    #: A Job that failed longer ago than this is history a CronJob keeps, not a current failure.
    window_seconds: float = Field(gt=0)
    #: The bound on one ``kubectl get``, held here as data.
    timeout_seconds: float = Field(gt=0)
    #: The CronJobs whose missing success is an ALARM; none is assumed.
    required_successes: tuple[ModelRequiredSuccess, ...] = ()
    #: Judge coverage from the databases that run; absent, only the named CronJobs are read.
    backup_coverage: ModelBackupCoverageSettings | None = None


class ModelK3sDatastoreSettings(BaseModel):
    """The k3s-datastore condition (OMN-28167): the cluster database's compaction age and file size, and their limits.

    No limit has a default, so an overlay that omits one is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The argv prefix that reaches a shell on the cluster's server host, with the right that reads the database folder.
    host_command: tuple[str, ...] = Field(min_length=1)
    #: The server's systemd unit, whose journal carries the compaction lines.
    unit: str = Field(min_length=1)
    database_path: str = Field(min_length=1)
    #: A newest successful compaction older than this alarms.
    max_compaction_age_seconds: float = Field(gt=0)
    #: A database file larger than this alarms.
    max_database_bytes: int = Field(gt=0)
    #: How far back the journal is read; at least the age bound, or a healthy server would read as stale.
    journal_window_seconds: float = Field(gt=0)
    #: The bound on one command.
    timeout_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def _window_covers_the_bound(self) -> ModelK3sDatastoreSettings:
        if self.journal_window_seconds < self.max_compaction_age_seconds:
            raise ValueError(
                "journal_window_seconds must be at least max_compaction_age_seconds"
            )
        return self


class ModelDeploymentNotReadySettings(BaseModel):
    """The deployment-not-ready condition (OMN-28596): which namespaces' Deployments are read, and how.

    The bound is not here: it is the settings store's record ``node_lab_alarm_deployment_not_ready``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The namespaces whose Deployments are read; none is assumed.
    namespaces: tuple[str, ...] = Field(min_length=1)
    #: The argv prefix that reaches kubectl where the lab cluster is. Its identity needs ``list`` on ``deployments``.
    kubectl_command: tuple[str, ...] = Field(min_length=1)
    #: The bound on one ``kubectl get``.
    timeout_seconds: float = Field(gt=0)
    #: Where the time each short Deployment was first seen is kept between runs.
    state_path: str = Field(min_length=1)


class ModelNodeUnreachableSettings(BaseModel):
    """The node-unreachable condition (OMN-27589): how the cluster is read and the bound on one read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The argv prefix that reaches kubectl where the lab cluster is. Its identity needs ``get`` on ``nodes/proxy``.
    kubectl_command: tuple[str, ...] = Field(min_length=1)
    #: The bound on one command.
    timeout_seconds: float = Field(gt=0)


class ModelRolloutNoRoomSettings(BaseModel):
    """The rollout-no-room condition (OMN-28116): how the cluster is read and how long a pod may wait for room.

    No value has a default, so an overlay that omits one is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The argv prefix that reaches kubectl where the lab cluster is. Its identity needs ``list`` on ``pods``.
    kubectl_command: tuple[str, ...] = Field(min_length=1)
    #: A rollout's pod unschedulable for longer than this alarms.
    unschedulable_bound_seconds: float = Field(gt=0)
    #: The bound on one command.
    timeout_seconds: float = Field(gt=0)


class ModelFiringAlertsSettings(BaseModel):
    """The firing-alerts condition (OMN-23934): which Prometheus is read and which of its alert rules reach a person.

    No value has a default, so an overlay that omits one is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The base URL of the Prometheus whose alerting rules are read.
    prometheus_url: str = Field(min_length=1)
    #: The alert rules whose firing series are delivered; a named rule Prometheus does not hold is INDETERMINATE.
    alert_names: tuple[str, ...] = Field(min_length=1)
    #: The bound on the one read.
    timeout_seconds: float = Field(gt=0)


class ModelHostDownAlarmSettings(BaseModel):
    """The host-down condition (OMN-28167): how a lab host is probed and how long it may be silent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The TCP port every row of the lab host table is connected to.
    probe_port: int = Field(ge=1, le=65535)
    #: The bound on one connect.
    probe_timeout_seconds: float = Field(gt=0)
    #: A host silent this long is down.
    down_after_seconds: int = Field(ge=1)
    #: A run whose every probe fails reads the observer's own link as suspect instead of every host as down.
    unknown_when_no_host_answers: bool
    #: Where each silent host's first failed probe is kept between runs.
    state_path: str = Field(min_length=1)


class ModelHandoffRefusalUnansweredSettings(BaseModel):
    """The handoff-refusal-unanswered condition (OMN-23242): whose notices, how long unanswered, how far back."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The ``from=`` lane of the refusal notices.
    controller_lane: str = Field(min_length=1)
    #: The GitHub organization a notice's short ``repo#n`` belongs to.
    organization: str = Field(min_length=1)
    #: How long a notice may go without an ACK or a later CLAIM before it alarms.
    unanswered_after_seconds: float = Field(gt=0)
    #: How far back notices and answers are read.
    lookback_seconds: float = Field(gt=0)
    page_size: int = Field(ge=1, le=5000)
    #: A read with rows left after this many pages is unread.
    max_pages: int = Field(ge=1)
    #: An open list that reaches this many entries is unread.
    open_prs_limit: int = Field(ge=1, le=MAX_LIST_LIMIT)
    timeout_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def _lookback_covers_the_bound(self) -> ModelHandoffRefusalUnansweredSettings:
        if self.lookback_seconds <= self.unanswered_after_seconds:
            raise ValueError("lookback_seconds must exceed unanswered_after_seconds")
        return self


class ModelHouseRouteDriftSettings(BaseModel):
    """The house-route-drift condition (OMN-23906): how the house rows are read, and how long each read may take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The argv that runs the query it is given on standard input against the routing overlay's database.
    rows_command: tuple[str, ...] = Field(min_length=1)
    #: The bound on the one rows read.
    timeout_seconds: float = Field(gt=0)
    #: The bound on one server's ``/models`` read.
    probe_timeout_seconds: float = Field(gt=0)


class ModelIdleRunnerSettings(BaseModel):
    """The idle-runner-waiting-job condition (OMN-28201): which repositories and runner labels, and how long a wait alarms."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The ``owner/name`` repositories whose queued jobs are read; the first one's owner is the runner organization.
    repositories: tuple[str, ...] = Field(min_length=1)
    #: The runner labels that tell the pools apart; a job or runner with none of them is not judged.
    labels: tuple[str, ...] = Field(min_length=2)
    #: A job queued longer than this, while a runner of another label is idle, alarms.
    wait_bound_seconds: float = Field(gt=0)
    #: Most workflow runs listed per repository and status.
    runs_limit: int = Field(ge=1, le=300)
    #: Most runs whose jobs are read per repository; the GitHub limit is shared.
    max_job_reads: int = Field(ge=1)
    #: The bound on one read over the bus.
    timeout_seconds: float = Field(gt=0)


class ModelEffectsHeldSettings(BaseModel):
    """The effects-held condition (OMN-23106): which groups, how long a hold counts, who is told."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The consumer group embeds the node's contract version, so it is matched by prefix and suffix.
    group_prefix: str = Field(min_length=1)
    group_suffix: str = Field(min_length=1)
    #: How long no group may hold a live member before this alarms.
    held_after_seconds: float = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    #: Where the hold clock and the episode's lane are kept between ticks.
    state_path: str = Field(min_length=1)
    escalation: ModelEscalationSettings


class ModelBrokerListenerSettings(BaseModel):
    """The broker-listener condition (OMN-23933): which listener addresses to dial, and for how long."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The dev broker's external listener addresses, the old config key ``kafka_bootstrap_servers``.
    bootstrap_servers: str = Field(min_length=1)
    #: The old script's own 10 s dial bound.
    timeout_seconds: float = Field(gt=0)


class ModelConditionPersistence(BaseModel):
    """How many consecutive breaching runs a subject needs before it alarms: no single-run alarms."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    persist_runs: int = Field(ge=1)
    #: Where each subject's count of consecutive breaching runs is kept between runs.
    streak_path: str = Field(min_length=1)


class ModelDeployAgentUnitSettings(BaseModel):
    """The dev deploy agent's systemd USER unit the heartbeat condition also reads (OMN-26316)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The unit file name on the host, e.g. ``deploy-agent-dev.service``. The scope is not a
    #: setting: the adapter always reads USER scope, where the agent lives.
    name: str = Field(min_length=1)
    #: The argv prefix that reaches a shell on the host the unit runs on, e.g. ``ssh -o BatchMode=yes <host>``.
    host_command: tuple[str, ...] = Field(min_length=1)
    #: The bound on one ``systemctl --user show``.
    timeout_seconds: float = Field(gt=0)


class ModelClusterApiSettings(BaseModel):
    """The cluster API the dev Deployments are listed from, with a mounted service account token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str = Field(min_length=1)
    namespace: str = Field(min_length=1)
    token_path: str = Field(min_length=1)
    #: The CA bundle that signs the API's certificate; absent, the system store is used.
    ca_path: str | None = None


class ModelLabRolloutRecordSettings(BaseModel):
    """The records the lab Kubernetes dev build and rollout write (OMN-23937).

    The build writes one tag per image into the lab registry; the rollout writes the image of each dev
    Deployment. The Deployments are listed by exactly one of ``workloads_command`` (an argv that prints a
    Deployment list as JSON) or ``cluster_api``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The lab registry's plain-HTTP base URL, without ``/v2``.
    registry_url: str = Field(min_length=1)
    #: The image the dev build pushes and the rollout applies, as the registry names it.
    image_repository: str = Field(min_length=1)
    #: The source repository whose head the build tags name.
    source_repository: str = Field(min_length=1)
    #: The Deployments the rollout moves; one held on its own tag is left out of this list.
    deployments: tuple[str, ...] = Field(min_length=1)
    workloads_command: tuple[str, ...] | None = Field(default=None, min_length=1)
    cluster_api: ModelClusterApiSettings | None = None

    @model_validator(mode="after")
    def _one_workload_reader(self) -> ModelLabRolloutRecordSettings:
        if (self.workloads_command is None) == (self.cluster_api is None):
            raise ValueError(
                "lab_record takes exactly one of workloads_command or cluster_api"
            )
        return self


class ModelDevTagHeartbeatSettings(BaseModel):
    """The dev-tag heartbeat condition (OMN-24400): the source to read, the repositories it must beat for, how old a beat may be.

    The source is exactly one of ``lab_record`` (OMN-23937) or a deploy agent's ``agent_url`` and
    ``endpoint_path``. With ``lab_record``, ``max_age_seconds`` is how long a built tag may go untaken.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The deploy agent's base URL, the old config key ``agent_url``.
    agent_url: str | None = Field(default=None, min_length=1)
    #: The path under the base URL that serves the heartbeat document.
    endpoint_path: str | None = Field(default=None, min_length=1)
    lab_record: ModelLabRolloutRecordSettings | None = None
    #: The tag-followed repositories the agent must carry a beat for, the old ``dev_tag_heartbeat_repositories``.
    repositories: tuple[str, ...] = Field(min_length=1)
    #: How old a beat's observed_at may be; the old script's 30 minute bound (two publish periods).
    max_age_seconds: float = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    persistence: ModelConditionPersistence
    #: The agent's systemd USER unit, read before the heartbeat so a stopped unit breaches on its
    #: own streak instead of waiting out the beat-age bound. Absent, the condition reads the
    #: heartbeat alone (the behaviour before OMN-26316), so every older overlay still loads.
    unit: ModelDeployAgentUnitSettings | None = None

    @model_validator(mode="after")
    def _one_source(self) -> ModelDevTagHeartbeatSettings:
        agent = (self.agent_url, self.endpoint_path, self.unit)
        if self.lab_record is not None:
            if any(value is not None for value in agent):
                raise ValueError(
                    "dev_tag_heartbeat takes exactly one source: lab_record, or the deploy agent's "
                    "agent_url, endpoint_path and unit"
                )
        elif self.agent_url is None or self.endpoint_path is None:
            raise ValueError(
                "dev_tag_heartbeat takes exactly one source: lab_record, or agent_url with endpoint_path"
            )
        return self


class ModelOnexDevImageStaleSettings(BaseModel):
    """The dev image staleness condition (OMN-27647): what runs in the dev namespace against the registry and the newest merge.

    Every host and address lives in the overlay, never in the code: ``host_command`` is the argv prefix that
    reaches a shell on the host that can run ``kubectl``, reach the registry and read the clone. The two bounds
    carry no default, so an overlay that omits one is refused.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    host_command: tuple[str, ...] = Field(min_length=1)
    namespace: str = Field(min_length=1)
    #: Label selector of the runtime workloads, e.g. ``app.kubernetes.io/part-of=<name>``.
    workload_selector: str = Field(min_length=1)
    #: The registry's ``tags/list`` URL for the runtime image, read from the host.
    registry_tags_url: str = Field(min_length=1)
    #: The runtime repository's clone on the host, and the branch whose newest merge is read.
    clone_path: str = Field(min_length=1)
    branch: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)
    #: A registry tag newer than the running one alarms once it is older than this.
    tag_lag_bound_seconds: float = Field(gt=0)
    #: A merge not in the newest tag alarms once it is older than this with no newer tag.
    merge_lag_bound_seconds: float = Field(gt=0)
    persistence: ModelConditionPersistence


class ModelHygieneHost(BaseModel):
    """One host whose disk hygiene evidence file the condition reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    #: The argv prefix that reaches a shell on this host.
    host_command: tuple[str, ...] = Field(min_length=1)


class ModelHygieneLastRunStaleSettings(BaseModel):
    """The hygiene last-run stale condition: hosts, evidence file, age bound."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hosts: tuple[ModelHygieneHost, ...] = Field(min_length=1)
    evidence_file: str = Field(min_length=1)
    max_age_seconds: float = Field(gt=0)
    timeout_seconds: float = Field(gt=0)
    persistence: ModelConditionPersistence


class ModelDelegationPickupWaitSettings(BaseModel):
    """The pick-up wait reading (OMN-19132 AC8). No field has a default: the settings store holds every bound."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Runs written longer ago than this are outside the window.
    window_seconds: float = Field(gt=0)
    #: A run waited too long above this.
    wait_above_ms: int = Field(gt=0)
    #: The condition alarms when the share of such runs passes this.
    share_above: float = Field(gt=0, lt=1)
    #: The read of the exposure is abandoned after this.
    timeout_seconds: float = Field(gt=0)
    #: The tenant the exposure is read for; the projection refuses a read without one.
    tenant: str = Field(min_length=1)


class ModelDelegationQueueWaitSettings(BaseModel):
    """The delegation queue-wait condition (OMN-19132): which receipts are read and what a breach is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The runs directory holding ``<run_id>/receipt.json``; may name environment variables.
    runs_dir: str = Field(min_length=1)
    #: A receipt modified longer ago than this is not judged.
    recent_window_seconds: float = Field(gt=0)
    #: A breach has a queue wait above this.
    queue_wait_above_ms: int = Field(gt=0)
    #: A breach has an execution time below this; a longer one is a slow inference, not this defect.
    execution_below_ms: int = Field(gt=0)
    #: Absent, the pick-up wait reading says it has no bound and raises nothing.
    pickup_wait: ModelDelegationPickupWaitSettings | None = None


class ModelDelegationChainCanarySettings(BaseModel):
    """The delegation chain canary condition (OMN-24400): which workflow's newest completed run decides, and how old it may be."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``owner/name`` of the repository whose scheduled workflow is the canary, the old config key ``repo``.
    repository: str = Field(min_length=1)
    #: The workflow file, the old ``chain_canary_workflow``.
    workflow: str = Field(min_length=1)
    #: The branch it runs on, the old ``chain_canary_branch``.
    branch: str = Field(min_length=1)
    #: The triggering events that count as a measurement; the old script admitted scheduled runs only.
    events: tuple[str, ...] = Field(min_length=1)
    #: How old the newest completed run may be: the old ``chain_canary_max_age_minutes`` (180) in seconds.
    max_age_seconds: float = Field(gt=0)
    #: Runs read per event, newest first.
    per_page: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0)
    persistence: ModelConditionPersistence


class ModelWorkLedgerProjectionStaleSettings(BaseModel):
    """The work-ledger projection condition (OMN-24400, OMN-28167): the age of the newest stored row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The next four named the ledger file the rows were once compared against. Nothing reads them: they are accepted
    #: so a settings document that still carries them loads, because a refused document stops every condition of this
    #: node. Drop them here once the document drops them.
    ledger_path: str | None = None
    ledger_source: Literal["file", "bus"] | None = None
    tail_bytes: int | None = None
    row_types: tuple[str, ...] | None = None
    #: What the alarm names as its subject, the projection's table.
    projection_name: str = Field(min_length=1)
    #: The oldest the newest stored row may be: the old ``work_ledger_max_lag_minutes`` (30) in seconds.
    max_lag_seconds: float = Field(gt=0)
    #: How far back from now the source is asked for its newest row.
    projection_window_seconds: float = Field(gt=0)
    #: A row stored in that window more than this long after its own stamp is late, even while the newest
    #: row is fresh. A document without it runs the newest-row check alone, and the run says so.
    max_store_delay_seconds: float | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(gt=0)
    persistence: ModelConditionPersistence


class ModelLaneCensusSettings(BaseModel):
    """The lane census conditions (OMN-24425): lane_drift and container_unhealthy read one census snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The snapshot JSON file read when no command is declared; the injection seam of the old script's state-directory fixture.
    snapshot_path: str = Field(min_length=1)
    #: argv whose stdout is the snapshot; declared, the run executes it instead of reading the file.
    snapshot_command: tuple[str, ...] | None = None
    #: The oldest ``emitted_at`` accepted: the old ``census_max_age_minutes`` (120) in seconds.
    max_age_seconds: float = Field(gt=0)
    #: The command's bound: the old script's 15 seconds.
    timeout_seconds: float = Field(gt=0)


class ModelLabPassReceiptSettings(BaseModel):
    """The lab-pass receipt condition (OMN-24425): the receipt of the sha the lane runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: ``owner/name`` whose workflow uploads the receipt artifact, the old config key ``repo``.
    repository: str = Field(min_length=1)
    #: The workflow file that uploads the receipt artifact.
    workflow: str = Field(min_length=1)
    #: The receipt lane value; the artifact is named ``lab-pass-receipt-<lane>-<sha>``.
    lane: str = Field(min_length=1)
    #: The deploy agent's base URL; ``GET <agent_url>/health`` carries ``loaded_code_sha``, the old ``agent_url``.
    agent_url: str = Field(min_length=1)
    #: The runtime ``/ready`` URL, tried when the agent answers no sha, the old ``ready_url``.
    ready_url: str | None = None
    #: Workflow runs read at the sha, newest first.
    runs_limit: int = Field(ge=1)
    #: The largest artifact archive fetched; the gateway refuses more than its own cap, so the overlay does too.
    max_archive_bytes: int = Field(ge=1, le=MAX_ARTIFACT_MAX_BYTES)
    timeout_seconds: float = Field(gt=0)


class ModelWatchedCondition(BaseModel):
    """One condition the stale-indeterminate verb watches, and the run record that holds its runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The condition name its run record carries.
    condition: str = Field(min_length=1)
    record_path: str = Field(min_length=1)


class ModelStaleIndeterminateSettings(BaseModel):
    """The stale-indeterminate condition (OMN-24425): a watched condition that has read INDETERMINATE run after run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    watched: tuple[ModelWatchedCondition, ...] = Field(min_length=1)
    #: Consecutive INDETERMINATE runs of one condition, newest first, with no OK or ALARM between them, before it alarms.
    #: Replaces the old script's 24 hour age: a run count needs no clock and follows each condition's own schedule.
    after_runs: int = Field(ge=2)
    #: How much of the end of each run-record file is read.
    tail_bytes: int = Field(ge=1)


class ModelVerdictRecordSettings(BaseModel):
    """The run record every journaled verb appends to, in the shape the broker lag record has."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: One file: ``{"finished_at", "reports": [{"condition", "outcome", "evidence"}]}`` per line.
    path: str = Field(min_length=1)


class ModelAlarmDeliveryWiring(BaseModel):
    """Names that this node's alarms are delivered through node_lab_alarm_deliver_effect (OMN-23906).

    That node's own overlay holds every destination, window and cell; this block only turns the delivery on.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool


class ModelLabAlarmOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    bus: ModelAlarmBackend
    manifest: ModelManifestSettings
    groups: ModelGroupDerivation
    lag: ModelLagSettings
    schedule: ModelLabAlarmSchedule
    injected_fault: str = Field(min_length=1)
    #: Read by the effects-held verbs alone. Absent, the broker lag verbs still run: a block that
    #: belongs to one condition must not stop another condition's reading (the 2026-11-09 stale read).
    effects_held: ModelEffectsHeldSettings | None = None
    #: Read by the broker-listener verbs alone; absent, the overlay still loads and the other verbs
    #: run, and the broker-listener verbs refuse it themselves, as the effects-held ones do theirs.
    broker_listener: ModelBrokerListenerSettings | None = None
    #: Read by the dev-tag heartbeat verbs alone; absent, the overlay still loads and the other verbs run.
    dev_tag_heartbeat: ModelDevTagHeartbeatSettings | None = None
    onex_dev_image_stale: ModelOnexDevImageStaleSettings | None = None
    #: Read by the hygiene-last-run-stale verbs alone; absent, the overlay still loads and the other verbs run.
    hygiene_last_run_stale: ModelHygieneLastRunStaleSettings | None = None
    #: Read by the delegation-queue-wait verbs alone; absent, the other verbs run and these refuse it themselves.
    delegation_queue_wait: ModelDelegationQueueWaitSettings | None = None
    #: Read by the delegation-chain-canary verbs alone; absent, the overlay still loads and the other verbs run.
    delegation_chain_canary: ModelDelegationChainCanarySettings | None = None
    #: Read by the work-ledger-projection-stale verbs alone; absent, the overlay still loads and the other verbs run.
    work_ledger_projection_stale: ModelWorkLedgerProjectionStaleSettings | None = None
    #: Read by the lane-drift and container-unhealthy verbs alone; absent, the overlay still loads and the other verbs run.
    #: Read by the container-restarts verbs alone; absent, the other verbs run and these refuse it themselves.
    container_restarts: ModelContainerRestartsSettings | None = None
    #: Read by the failed-jobs verbs alone; absent, the other verbs run and these refuse it themselves.
    failed_jobs: ModelFailedJobsSettings | None = None
    #: Read by the firing-alerts verbs alone; absent, the other verbs run and these refuse it themselves.
    firing_alerts: ModelFiringAlertsSettings | None = None
    #: Read by the k3s-datastore verbs alone; absent, the other verbs run and these refuse it themselves.
    k3s_datastore: ModelK3sDatastoreSettings | None = None
    #: Read by the node-unreachable verbs alone; absent, the other verbs run and these refuse it themselves.
    node_unreachable: ModelNodeUnreachableSettings | None = None
    #: Read by the rollout-no-room verbs alone; absent, the other verbs run and these refuse it themselves.
    rollout_no_room: ModelRolloutNoRoomSettings | None = None
    #: Read by the deployment-not-ready verbs alone; absent, the other verbs run and these refuse it themselves.
    deployment_not_ready: ModelDeploymentNotReadySettings | None = None
    #: Read by the host-down verbs alone; absent, the other verbs run and these refuse it themselves.
    host_down: ModelHostDownAlarmSettings | None = None
    #: Read by the house-route-drift verbs alone; absent, the other verbs run and these refuse it themselves.
    house_route_drift: ModelHouseRouteDriftSettings | None = None
    #: Read by the idle-runner-waiting-job verbs alone; absent, the other verbs run and these refuse it themselves.
    idle_runner_waiting_job: ModelIdleRunnerSettings | None = None
    #: Read by the handoff-refusal-unanswered verbs alone; absent, the other verbs run and these refuse it themselves.
    handoff_refusal_unanswered: ModelHandoffRefusalUnansweredSettings | None = None
    lane_census: ModelLaneCensusSettings | None = None
    #: Read by the lab-pass-receipt verbs alone; absent, the overlay still loads and the other verbs run.
    lab_pass_receipt: ModelLabPassReceiptSettings | None = None
    #: Read by the stale-indeterminate verbs alone; absent, the overlay still loads and the other verbs run.
    stale_indeterminate: ModelStaleIndeterminateSettings | None = None
    #: Where the journaled verbs append their runs, which the stale-indeterminate verb reads; absent, no verb journals.
    verdict_record: ModelVerdictRecordSettings | None = None
    #: One schedule per condition, keyed by the verb its unit runs (OMN-24400); the ``schedule`` block stays the broker lag's.
    #: Absent, only the broker lag has a schedule.
    condition_schedules: dict[str, ModelLabAlarmSchedule] | None = None
    #: Absent, nothing is delivered: an overlay written before the delivery existed loads and runs unchanged.
    alarm_delivery: ModelAlarmDeliveryWiring | None = None

    @model_validator(mode="after")
    def _shape(self) -> ModelLabAlarmOverlay:
        keys = [(n.package, n.node) for n in self.groups.nodes]
        if len(keys) != len(set(keys)):
            raise ValueError("a declared node is listed twice")
        schedules = self.condition_schedules or {}
        unknown = sorted(set(schedules) - set(SCHEDULABLE_VERBS))
        if unknown:
            raise ValueError(
                f"condition_schedules names {unknown}, which is not a schedulable verb"
            )
        units = [self.schedule.unit_name, *(s.unit_name for s in schedules.values())]
        labels = [
            self.schedule.launchd_label,
            *(s.launchd_label for s in schedules.values()),
        ]
        if len(units) != len(set(units)) or len(labels) != len(set(labels)):
            raise ValueError("two schedules share a unit name or a launchd label")
        return self


def load_overlay(environ: Mapping[str, str] | None = None) -> ModelLabAlarmOverlay:
    return load_structured_overlay(NODE_NAME, ModelLabAlarmOverlay, environ)


#: The settings store record that holds the db-standby condition's login and limits (OMN-28366).
DB_STANDBY_RECORD = "node_lab_alarm_db_standby"


#: The settings store record that holds the deployment-not-ready bound (OMN-28596).
DEPLOYMENT_NOT_READY_RECORD = "node_lab_alarm_deployment_not_ready"


def load_deployment_not_ready_bound(
    environ: Mapping[str, str] | None = None,
) -> ModelDeploymentNotReadyBound | None:
    """The bound's record from the settings store's table, None when the store holds none; no file holds its value."""
    from omnimarket.handlers.settings.settings_cli import open_live_settings_table

    try:
        return load_structured_overlay(
            DEPLOYMENT_NOT_READY_RECORD,
            ModelDeploymentNotReadyBound,
            environ,
            store=open_live_settings_table()[0],
            files=False,
        )
    except NodeOverlayNotFoundError:
        return None


def load_db_standby_settings(
    environ: Mapping[str, str] | None = None,
) -> ModelDbStandbySettings:
    """The db-standby record, read from the settings store's table; no file holds a value of it."""
    from omnimarket.handlers.settings.settings_cli import open_live_settings_table

    return load_structured_overlay(
        DB_STANDBY_RECORD,
        ModelDbStandbySettings,
        environ,
        store=open_live_settings_table()[0],
        files=False,
    )


__all__ = [
    "DEPLOYMENT_NOT_READY_RECORD",
    "NODE_NAME",
    "SCHEDULABLE_VERBS",
    "ModelAlarmBackend",
    "ModelAlarmDeliveryWiring",
    "ModelBackupCoverageEntry",
    "ModelBackupCoverageSettings",
    "ModelBrokerListenerSettings",
    "ModelClusterApiSettings",
    "ModelConditionPersistence",
    "ModelContainerRestartsSettings",
    "ModelDeclaredNode",
    "ModelDelegationChainCanarySettings",
    "ModelDelegationPickupWaitSettings",
    "ModelDelegationQueueWaitSettings",
    "ModelDeployAgentUnitSettings",
    "ModelDeploymentNotReadySettings",
    "ModelDevTagHeartbeatSettings",
    "ModelEffectsHeldSettings",
    "ModelEscalationSettings",
    "ModelFailedJobsSettings",
    "ModelFiringAlertsSettings",
    "ModelGroupDerivation",
    "ModelHandoffRefusalUnansweredSettings",
    "ModelHostDownAlarmSettings",
    "ModelHouseRouteDriftSettings",
    "ModelHygieneHost",
    "ModelHygieneLastRunStaleSettings",
    "ModelIdleRunnerSettings",
    "ModelK3sDatastoreSettings",
    "ModelLabAlarmOverlay",
    "ModelLabAlarmSchedule",
    "ModelLabAlarmScheduleHost",
    "ModelLabPassReceiptSettings",
    "ModelLabRolloutRecordSettings",
    "ModelLagGrowthRule",
    "ModelLagSettings",
    "ModelLaneCensusSettings",
    "ModelManifestResilience",
    "ModelManifestSettings",
    "ModelNodeUnreachableSettings",
    "ModelOnexDevImageStaleSettings",
    "ModelPodClusterApiSettings",
    "ModelPodRestartNamespace",
    "ModelPodRestartSettings",
    "ModelRequiredSuccess",
    "ModelRolloutNoRoomSettings",
    "ModelStaleIndeterminateSettings",
    "ModelVerdictRecordSettings",
    "ModelWatchedCondition",
    "ModelWorkLedgerProjectionStaleSettings",
    "load_deployment_not_ready_bound",
    "load_overlay",
]
