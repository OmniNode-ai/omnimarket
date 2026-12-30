# SPDX-License-Identifier: Apache-2.0
"""Runtime wiring for the ONEX node_lab_alarm condition verbs.

This module wires the four new lab-alarm operations (lane_census,
lab_pass_receipt, loaded_code_sha, stale_indeterminate) to the CLI, following the shape of
the dev-tag-heartbeat exemplar: handler builders are chosen from tables
keyed by the overlay's bus backend, and each run_* function prints
EVENT / summary / ALARM / DELIVERY lines and returns an exit code.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.scm.handler_gateway_read_client import (
    HandlerGatewayReadClient,
)
from omnimarket.handlers.state_path import resolve_state_path
from omnimarket.models.node_overlays.model_node_overlays import ModelPrStateReadOverlay
from omnimarket.nodes.node_host_down_compute.handlers.handler_host_down import (
    HandlerHostDown,
)
from omnimarket.nodes.node_host_down_reading_effect.adapters.fakes import (
    FakeHostProber,
)
from omnimarket.nodes.node_host_down_reading_effect.adapters.probes import (
    TcpHostProber,
)
from omnimarket.nodes.node_host_down_reading_effect.protocols import (
    ProtocolHostProber,
)
from omnimarket.nodes.node_lab_alarm.adapters.condition_adapters import (
    CommandCensusSource,
    FileCensusSource,
    FileRunRecordReader,
    InMemoryCensusSource,
    InMemoryDeliveredShaSource,
    InMemoryLabPassReceiptSource,
    InMemoryRunRecordReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.delegation_pickup_adapters import (
    InMemoryDelegationPickupSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.delegation_receipt_adapters import (
    FileDelegationReceiptSource,
    InMemoryDelegationReceiptSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.handoff_adapters import (
    BusHandoffRows,
    GatewayOpenPrs,
    InMemoryHandoffRows,
    InMemoryOpenPrs,
    route_gateway_read,
)
from omnimarket.nodes.node_lab_alarm.adapters.house_route_adapters import (
    CommandHouseRouteRowReader,
    HttpServedModelReader,
    InMemoryHouseRouteRowReader,
    InMemoryRouteLadderReader,
    InMemoryServedModelReader,
    StoreRouteLadderReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.inmemory_adapters import (
    InMemoryDevImageSource,
    InMemoryGrowthStreaks,
    InMemoryHygieneLastRunSource,
    InMemoryRunRecords,
)
from omnimarket.nodes.node_lab_alarm.adapters.job_adapters import (
    InMemoryJobReader,
    SshKubectlJobReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.k3s_datastore_adapters import (
    InMemoryK3sDatastoreReader,
    SshK3sDatastoreReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.node_kubelet_adapters import (
    InMemoryNodeKubeletReader,
    KubectlNodeKubeletReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.receipt_adapters import (
    GatewayLabPassReceiptSource,
    HttpDeliveredShaSource,
)
from omnimarket.nodes.node_lab_alarm.adapters.restart_adapters import (
    InMemoryPodRestartReader,
    InMemoryRestartBounds,
    InMemoryRestartReader,
    KubectlPodRestartReader,
    SshDockerRestartReader,
    YamlLaneManifestBounds,
)
from omnimarket.nodes.node_lab_alarm.adapters.rollout_pod_adapters import (
    InMemoryRolloutPodReader,
    KubectlRolloutPodReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.routed_delivery_adapters import (
    build_routed_delivery,
)
from omnimarket.nodes.node_lab_alarm.adapters.runner_adapters import (
    BusFleetReader,
    GatewayQueuedJobReader,
    InMemoryFleetReader,
    InMemoryQueuedJobReader,
)
from omnimarket.nodes.node_lab_alarm.adapters.runtime_adapters import (
    FileGrowthStreaks,
    FileRunRecords,
    SshConfigAddress,
    SshDevImageSource,
    SshHygieneLastRunSource,
    lane_client_kwargs,
)
from omnimarket.nodes.node_lab_alarm.adapters.topic_consumer_adapters import (
    InMemoryTopicConsumers,
    KafkaTopicConsumers,
)
from omnimarket.nodes.node_lab_alarm.handlers.alarm_route import (
    HandlerAlarmSeverityRoute,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_container_restarts import (
    HandlerContainerRestarts,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_container_restarts import (
    events_for as container_restarts_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_container_restarts import (
    load_topics as container_restarts_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_check_tenant_failing import (
    HandlerDelegationCheckTenantFailing,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_check_tenant_failing import (
    events_for as delegation_check_tenant_failing_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_check_tenant_failing import (
    load_rules as delegation_check_tenant_failing_load_rules,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_check_tenant_failing import (
    load_topics as delegation_check_tenant_failing_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_consumer_live import (
    HandlerDelegationConsumerLive,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_consumer_live import (
    events_for as delegation_consumer_live_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_consumer_live import (
    load_settings as delegation_consumer_live_load_settings,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_consumer_live import (
    load_topics as delegation_consumer_live_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    HandlerDelegationQueueWait,
    HttpDelegationPickupSource,
    load_pickup_exposure,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    events_for as delegation_queue_wait_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_delegation_queue_wait import (
    load_topics as delegation_queue_wait_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_deployment_not_ready import (
    HandlerDeploymentNotReady,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_deployment_not_ready import (
    events_for as deployment_not_ready_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_deployment_not_ready import (
    load_topics as deployment_not_ready_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_failed_jobs import (
    HandlerFailedJobs,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_failed_jobs import (
    events_for as failed_jobs_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_failed_jobs import (
    load_topics as failed_jobs_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_handoff_refusal_unanswered import (
    HandlerHandoffRefusalUnanswered,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_handoff_refusal_unanswered import (
    events_for as handoff_refusal_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_handoff_refusal_unanswered import (
    load_topics as handoff_refusal_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_host_down_alarm import (
    HandlerHostDownAlarm,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_host_down_alarm import (
    events_for as host_down_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_host_down_alarm import (
    load_topics as host_down_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_house_route_drift import (
    HandlerHouseRouteDrift,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_house_route_drift import (
    events_for as house_route_drift_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_hygiene_last_run_stale import (
    HandlerHygieneLastRunStale,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_hygiene_last_run_stale import (
    events_for as hygiene_last_run_stale_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_hygiene_last_run_stale import (
    load_topics as hygiene_last_run_stale_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_idle_runner_waiting_job import (
    HandlerIdleRunnerWaitingJob,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_idle_runner_waiting_job import (
    events_for as idle_runner_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_idle_runner_waiting_job import (
    load_topics as idle_runner_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_k3s_datastore import (
    HandlerK3sDatastore,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_k3s_datastore import (
    events_for as k3s_datastore_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_k3s_datastore import (
    load_topics as k3s_datastore_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_lab_pass_receipt import (
    HandlerLabPassReceipt,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_lab_pass_receipt import (
    events_for as lab_pass_receipt_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_lab_pass_receipt import (
    load_topics as lab_pass_receipt_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_lane_census import (
    HandlerLaneCensus,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_lane_census import (
    events_for as lane_census_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_lane_census import (
    load_topics as lane_census_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_loaded_code_sha import (
    HandlerLoadedCodeSha,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_loaded_code_sha import (
    events_for as loaded_code_sha_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_loaded_code_sha import (
    load_topics as loaded_code_sha_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_node_unreachable import (
    HandlerNodeUnreachable,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_node_unreachable import (
    events_for as node_unreachable_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_node_unreachable import (
    load_topics as node_unreachable_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_onex_dev_image_stale import (
    HandlerOnexDevImageStale,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_onex_dev_image_stale import (
    events_for as onex_dev_image_stale_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_onex_dev_image_stale import (
    load_topics as onex_dev_image_stale_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_rollout_no_room import (
    HandlerRolloutNoRoom,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_rollout_no_room import (
    events_for as rollout_no_room_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_rollout_no_room import (
    load_topics as rollout_no_room_load_topics,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_stale_indeterminate import (
    HandlerStaleIndeterminate,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_stale_indeterminate import (
    events_for as stale_indeterminate_events_for,
)
from omnimarket.nodes.node_lab_alarm.handlers.handler_stale_indeterminate import (
    load_topics as stale_indeterminate_load_topics,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_container_restarts import (
    EnumContainerRestartsFault,
    EnumContainerRestartsOutcome,
    ModelContainerRestartsCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_check_tenant import (
    ModelDelegationCheckTenantCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_consumer_live import (
    EnumDelegationConsumerLiveOutcome,
    ModelDelegationConsumerLiveCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    EnumDelegationQueueWaitOutcome,
    ModelDelegationQueueWaitCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_deployment_not_ready import (
    EnumDeploymentNotReadyOutcome,
    ModelDeploymentNotReadyCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_failed_jobs import (
    EnumFailedJobsOutcome,
    ModelFailedJobsCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_handoff_refusal_unanswered import (
    EnumHandoffRefusalOutcome,
    ModelHandoffRefusalCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_host_down import (
    EnumHostDownAlarmOutcome,
    ModelHostDownAlarmCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_house_route_drift import (
    EnumHouseRouteDriftOutcome,
    ModelHouseRouteDriftCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_hygiene_last_run_stale import (
    EnumHygieneLastRunStaleOutcome,
    ModelHygieneLastRunStaleCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_idle_runner import (
    EnumIdleRunnerOutcome,
    ModelIdleRunnerCommand,
    ModelQueuedJobsReading,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_k3s_datastore import (
    EnumK3sDatastoreOutcome,
    ModelK3sDatastoreCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_lab_pass_receipt import (
    EnumLabPassReceiptFault,
    EnumLabPassReceiptOutcome,
    ModelLabPassReceiptCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_lane_census import (
    EnumLaneCensusCondition,
    EnumLaneCensusFault,
    EnumLaneCensusOutcome,
    ModelLaneCensusCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_loaded_code_sha import (
    EnumLoadedCodeShaOutcome,
    ModelLoadedCodeShaRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_node_unreachable import (
    EnumNodeUnreachableOutcome,
    ModelNodeUnreachableCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_onex_dev_image_stale import (
    EnumOnexDevImageStaleOutcome,
    ModelOnexDevImageStaleCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_rollout_no_room import (
    EnumRolloutNoRoomOutcome,
    ModelRolloutNoRoomCommand,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_stale_indeterminate import (
    EnumStaleIndeterminateFault,
    EnumStaleIndeterminateOutcome,
    ModelStaleIndeterminateCommand,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    DEPLOYMENT_NOT_READY_RECORD,
    ModelContainerRestartsSettings,
    ModelDelegationQueueWaitSettings,
    ModelDeploymentNotReadySettings,
    ModelFailedJobsSettings,
    ModelHandoffRefusalUnansweredSettings,
    ModelHostDownAlarmSettings,
    ModelHouseRouteDriftSettings,
    ModelHygieneLastRunStaleSettings,
    ModelIdleRunnerSettings,
    ModelK3sDatastoreSettings,
    ModelLabAlarmOverlay,
    ModelLabPassReceiptSettings,
    ModelLaneCensusSettings,
    ModelNodeUnreachableSettings,
    ModelOnexDevImageStaleSettings,
    ModelPodRestartSettings,
    ModelStaleIndeterminateSettings,
    load_deployment_not_ready_bound,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    NotReadyBoundUnreadableError,
    ProtocolContainerRestartReader,
    ProtocolDelegationPickupSource,
    ProtocolDelegationReceiptSource,
    ProtocolDeploymentReader,
    ProtocolDevImageSource,
    ProtocolGrowthStreakStore,
    ProtocolHouseRouteRowReader,
    ProtocolHygieneLastRunSource,
    ProtocolJobReader,
    ProtocolK3sDatastoreReader,
    ProtocolLabHostTable,
    ProtocolNodeKubeletReader,
    ProtocolPodRestartReader,
    ProtocolQueuedJobReader,
    ProtocolRestartBoundSource,
    ProtocolRolloutPodReader,
    ProtocolRouteLadderReader,
    ProtocolRunnerReader,
    ProtocolServedModelReader,
    ProtocolTopicConsumerReader,
    RunRecordUnwritableError,
)
from omnimarket.nodes.node_lab_alarm.runtime_lab_alarm_db_standby import (
    db_standby_ports,
    run_db_standby,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    load_overlay as load_delivery_overlay,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_placement import (
    load_host_table,
)

__all__ = [
    "CONDITION_VERBS",
    "JOURNALED_EXIT_VERBS",
    "add_condition_parsers",
    "build_container_restarts_handler",
    "build_failed_jobs_reader",
    "build_hygiene_last_run_stale_ports",
    "build_lab_pass_receipt_handler",
    "build_lane_census_handler",
    "build_loaded_code_sha_handler",
    "build_onex_dev_image_stale_ports",
    "build_stale_indeterminate_handler",
    "journal_exit",
    "read_store_not_ready_bound",
    "run_condition_verb",
    "run_container_restarts",
    "run_delegation_check_tenant_failing",
    "run_delegation_queue_wait",
    "run_deployment_not_ready",
    "run_failed_jobs",
    "run_handoff_refusal_unanswered",
    "run_house_route_drift",
    "run_hygiene_last_run_stale",
    "run_idle_runner_waiting_job",
    "run_lab_pass_receipt",
    "run_lane_census",
    "run_loaded_code_sha",
    "run_onex_dev_image_stale",
    "run_rollout_no_room",
    "run_stale_indeterminate",
]

# ---------------------------------------------------------------------------
# Delivery / records helpers
# ---------------------------------------------------------------------------


def _delivery_for(overlay: ModelLabAlarmOverlay) -> HandlerAlarmSeverityRoute | None:
    """Return the delivery handler when the overlay declares and enables it."""
    if overlay.alarm_delivery is None or not overlay.alarm_delivery.enabled:
        return None
    return build_routed_delivery(load_delivery_overlay(), alarm_overlay=overlay)


def _inmemory_records(
    overlay: ModelLabAlarmOverlay,
) -> InMemoryRunRecords | FileRunRecords | None:
    return InMemoryRunRecords()


def _runtime_records(
    overlay: ModelLabAlarmOverlay,
) -> InMemoryRunRecords | FileRunRecords | None:
    if overlay.verdict_record is None:
        return None
    return FileRunRecords(Path(overlay.verdict_record.path))


_RECORDS_BACKEND_BUILDERS: dict[
    str,
    Callable[[ModelLabAlarmOverlay], InMemoryRunRecords | FileRunRecords | None],
] = {
    "inmemory": _inmemory_records,
    "runtime": _runtime_records,
}


def _records_for(
    overlay: ModelLabAlarmOverlay,
) -> InMemoryRunRecords | FileRunRecords | None:
    """The run-record store of the overlay's backend; the runtime backend keeps none until verdict_record is declared."""
    return _RECORDS_BACKEND_BUILDERS[overlay.bus.backend](overlay)


# ---------------------------------------------------------------------------
# Handler builders
# ---------------------------------------------------------------------------


def _inmemory_lane_census_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLaneCensusSettings,
    condition: EnumLaneCensusCondition,
    clock: Callable[[], datetime],
) -> HandlerLaneCensus:
    return HandlerLaneCensus(
        condition=condition,
        settings=settings,
        source=InMemoryCensusSource(error="no fixture census"),
        delivery=_delivery_for(overlay),
        records=_records_for(overlay),
        clock=clock,
    )


def _runtime_lane_census_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLaneCensusSettings,
    condition: EnumLaneCensusCondition,
    clock: Callable[[], datetime],
) -> HandlerLaneCensus:
    if settings.snapshot_command is not None:
        source: CommandCensusSource | FileCensusSource = CommandCensusSource(
            settings.snapshot_command,
            settings.timeout_seconds,
        )
    else:
        source = FileCensusSource(Path(settings.snapshot_path))
    return HandlerLaneCensus(
        condition=condition,
        settings=settings,
        source=source,
        delivery=_delivery_for(overlay),
        records=_records_for(overlay),
        clock=clock,
    )


_LANE_CENSUS_BACKEND_BUILDERS: dict[
    str,
    Callable[
        [
            ModelLabAlarmOverlay,
            ModelLaneCensusSettings,
            EnumLaneCensusCondition,
            Callable[[], datetime],
        ],
        HandlerLaneCensus,
    ],
] = {
    "inmemory": _inmemory_lane_census_handler,
    "runtime": _runtime_lane_census_handler,
}


def build_lane_census_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLaneCensusSettings,
    condition: EnumLaneCensusCondition,
    clock: Callable[[], datetime],
) -> HandlerLaneCensus:
    """The lane-census handler wired to the overlay's backend."""
    return _LANE_CENSUS_BACKEND_BUILDERS[overlay.bus.backend](
        overlay, settings, condition, clock
    )


def _inmemory_lab_pass_receipt_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLabPassReceiptSettings,
    clock: Callable[[], datetime],
) -> HandlerLabPassReceipt:
    return HandlerLabPassReceipt(
        settings=settings,
        sha_source=InMemoryDeliveredShaSource(error="no fixture sha"),
        receipts=InMemoryLabPassReceiptSource(),
        delivery=_delivery_for(overlay),
        records=_records_for(overlay),
        clock=clock,
    )


def _runtime_lab_pass_receipt_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLabPassReceiptSettings,
    clock: Callable[[], datetime],
) -> HandlerLabPassReceipt:
    return HandlerLabPassReceipt(
        settings=settings,
        sha_source=HttpDeliveredShaSource(
            settings.agent_url,
            settings.ready_url,
            settings.timeout_seconds,
        ),
        receipts=GatewayLabPassReceiptSource(settings),
        delivery=_delivery_for(overlay),
        records=_records_for(overlay),
        clock=clock,
    )


_LAB_PASS_RECEIPT_BACKEND_BUILDERS: dict[
    str,
    Callable[
        [ModelLabAlarmOverlay, ModelLabPassReceiptSettings, Callable[[], datetime]],
        HandlerLabPassReceipt,
    ],
] = {
    "inmemory": _inmemory_lab_pass_receipt_handler,
    "runtime": _runtime_lab_pass_receipt_handler,
}


def build_lab_pass_receipt_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLabPassReceiptSettings,
    clock: Callable[[], datetime],
) -> HandlerLabPassReceipt:
    """The lab-pass-receipt handler wired to the overlay's backend."""
    return _LAB_PASS_RECEIPT_BACKEND_BUILDERS[overlay.bus.backend](
        overlay, settings, clock
    )


def _inmemory_loaded_code_sha_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLabPassReceiptSettings,
    clock: Callable[[], datetime],
) -> HandlerLoadedCodeSha:
    return HandlerLoadedCodeSha(
        sha_source=InMemoryDeliveredShaSource(error="no fixture sha")
    )


def _runtime_loaded_code_sha_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLabPassReceiptSettings,
    clock: Callable[[], datetime],
) -> HandlerLoadedCodeSha:
    return HandlerLoadedCodeSha(
        sha_source=HttpDeliveredShaSource(
            settings.agent_url,
            settings.ready_url,
            settings.timeout_seconds,
        )
    )


_LOADED_CODE_SHA_BACKEND_BUILDERS: dict[
    str,
    Callable[
        [ModelLabAlarmOverlay, ModelLabPassReceiptSettings, Callable[[], datetime]],
        HandlerLoadedCodeSha,
    ],
] = {
    "inmemory": _inmemory_loaded_code_sha_handler,
    "runtime": _runtime_loaded_code_sha_handler,
}


def build_loaded_code_sha_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelLabPassReceiptSettings,
    clock: Callable[[], datetime],
) -> HandlerLoadedCodeSha:
    """The loaded-code-sha handler wired to the overlay's backend."""
    return _LOADED_CODE_SHA_BACKEND_BUILDERS[overlay.bus.backend](
        overlay, settings, clock
    )


def _inmemory_stale_indeterminate_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelStaleIndeterminateSettings,
    clock: Callable[[], datetime],
) -> HandlerStaleIndeterminate:
    return HandlerStaleIndeterminate(
        settings=settings,
        reader=InMemoryRunRecordReader(),
        delivery=_delivery_for(overlay),
        records=_records_for(overlay),
        clock=clock,
    )


def _runtime_stale_indeterminate_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelStaleIndeterminateSettings,
    clock: Callable[[], datetime],
) -> HandlerStaleIndeterminate:
    watched_paths: Mapping[str, Path] = {
        w.condition: Path(w.record_path) for w in settings.watched
    }
    return HandlerStaleIndeterminate(
        settings=settings,
        reader=FileRunRecordReader(watched_paths, settings.tail_bytes),
        delivery=_delivery_for(overlay),
        records=_records_for(overlay),
        clock=clock,
    )


_STALE_INDETERMINATE_BACKEND_BUILDERS: dict[
    str,
    Callable[
        [ModelLabAlarmOverlay, ModelStaleIndeterminateSettings, Callable[[], datetime]],
        HandlerStaleIndeterminate,
    ],
] = {
    "inmemory": _inmemory_stale_indeterminate_handler,
    "runtime": _runtime_stale_indeterminate_handler,
}


def build_stale_indeterminate_handler(
    overlay: ModelLabAlarmOverlay,
    settings: ModelStaleIndeterminateSettings,
    clock: Callable[[], datetime],
) -> HandlerStaleIndeterminate:
    """The stale-indeterminate handler wired to the overlay's backend."""
    return _STALE_INDETERMINATE_BACKEND_BUILDERS[overlay.bus.backend](
        overlay, settings, clock
    )


def _inmemory_restart_sources(
    settings: ModelContainerRestartsSettings,
) -> tuple[ProtocolRestartBoundSource, ProtocolContainerRestartReader]:
    return InMemoryRestartBounds(), InMemoryRestartReader()


def _runtime_restart_sources(
    settings: ModelContainerRestartsSettings,
) -> tuple[ProtocolRestartBoundSource, ProtocolContainerRestartReader]:
    return (
        YamlLaneManifestBounds(
            settings.lane_manifest, settings.census_lane, os.environ
        ),
        SshDockerRestartReader(settings.docker_command),
    )


_RESTART_SOURCES: dict[
    str,
    Callable[
        [ModelContainerRestartsSettings],
        tuple[ProtocolRestartBoundSource, ProtocolContainerRestartReader],
    ],
] = {
    "inmemory": _inmemory_restart_sources,
    "runtime": _runtime_restart_sources,
}


def build_container_restarts_handler(
    overlay: ModelLabAlarmOverlay, settings: ModelContainerRestartsSettings
) -> HandlerContainerRestarts:
    """The restarts handler wired to the overlay's backend: the lane manifest and ssh docker on the runtime backend, fixtures in memory."""
    bounds, reader = _RESTART_SOURCES[overlay.bus.backend](settings)
    return HandlerContainerRestarts(
        settings=settings,
        bounds=bounds,
        reader=reader,
        delivery=_delivery_for(overlay),
        pods=_pod_restart_reader(overlay, settings),
    )


def _inmemory_pod_restart_reader(
    settings: ModelPodRestartSettings,
) -> ProtocolPodRestartReader:
    return InMemoryPodRestartReader()


def _runtime_pod_restart_reader(
    settings: ModelPodRestartSettings,
) -> ProtocolPodRestartReader:
    return KubectlPodRestartReader(settings.kubectl_command)


_POD_RESTART_READERS: dict[
    str, Callable[[ModelPodRestartSettings], ProtocolPodRestartReader]
] = {
    "inmemory": _inmemory_pod_restart_reader,
    "runtime": _runtime_pod_restart_reader,
}


def _pod_restart_reader(
    overlay: ModelLabAlarmOverlay, settings: ModelContainerRestartsSettings
) -> ProtocolPodRestartReader | None:
    """None when the settings declare no cluster; else the reader of the overlay's backend."""
    if settings.kubernetes is None:
        return None
    return _POD_RESTART_READERS[overlay.bus.backend](settings.kubernetes)


def _inmemory_job_reader(settings: ModelFailedJobsSettings) -> ProtocolJobReader:
    return InMemoryJobReader()


def _runtime_job_reader(settings: ModelFailedJobsSettings) -> ProtocolJobReader:
    return SshKubectlJobReader(settings.kubectl_command)


_JOB_READERS: dict[str, Callable[[ModelFailedJobsSettings], ProtocolJobReader]] = {
    "inmemory": _inmemory_job_reader,
    "runtime": _runtime_job_reader,
}


def build_failed_jobs_reader(
    overlay: ModelLabAlarmOverlay, settings: ModelFailedJobsSettings
) -> ProtocolJobReader:
    """The Job reader of the overlay's backend: kubectl through the overlay's prefix on the runtime backend, fixtures in memory."""
    return _JOB_READERS[overlay.bus.backend](settings)


def read_store_not_ready_bound() -> int:
    """The deployment-not-ready bound from the settings store; an unset or unread one is named."""
    key = f"{DEPLOYMENT_NOT_READY_RECORD}.max_not_ready_seconds"
    try:
        record = load_deployment_not_ready_bound()
    except Exception as exc:  # every failure is one fact: the bound was not read
        raise NotReadyBoundUnreadableError(
            f"{key} was not read: {type(exc).__name__}"
        ) from None
    if record is None:
        raise NotReadyBoundUnreadableError(f"{key} is unset in the settings store")
    return record.max_not_ready_seconds


def _inmemory_not_ready_bound() -> int:
    raise NotReadyBoundUnreadableError("no fixture bound")


#: Backend to (Deployment reader, bound source).
_DEPLOYMENT_NOT_READY_PORTS: dict[
    str,
    Callable[
        [ModelDeploymentNotReadySettings],
        tuple[ProtocolDeploymentReader, Callable[[], int]],
    ],
] = {
    "inmemory": lambda _settings: (InMemoryJobReader(), _inmemory_not_ready_bound),
    "runtime": lambda settings: (
        SshKubectlJobReader(settings.kubectl_command),
        read_store_not_ready_bound,
    ),
}

_DEPLOYMENT_NOT_READY_EXIT: dict[EnumDeploymentNotReadyOutcome, int] = {
    EnumDeploymentNotReadyOutcome.OK: 0,
    EnumDeploymentNotReadyOutcome.ALARM: 2,
    EnumDeploymentNotReadyOutcome.INDETERMINATE: 3,
}


def run_deployment_not_ready(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerDeploymentNotReady | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One deployment-not-ready tick."""
    settings = overlay.deployment_not_ready
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED deployment_not_ready: the overlay has no deployment_not_ready block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        reader, bound = _DEPLOYMENT_NOT_READY_PORTS[overlay.bus.backend](settings)
        handler = HandlerDeploymentNotReady(
            settings=settings,
            reader=reader,
            bound=bound,
            since=FileGrowthStreaks(
                resolve_state_path(
                    settings.state_path,
                    purpose="lab deployment-not-ready first-seen store",
                )
            ),
            clock=lambda: datetime.now(UTC),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDeploymentNotReadyCommand(
            correlation_id=f"lab-alarm-deployment-not-ready-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in deployment_not_ready_events_for(
        result, deployment_not_ready_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"DEPLOYMENT-NOT-READY outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"READ {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _DEPLOYMENT_NOT_READY_EXIT[EnumDeploymentNotReadyOutcome.ALARM]
    return _DEPLOYMENT_NOT_READY_EXIT[result.outcome]


def _inmemory_k3s_datastore_reader(
    settings: ModelK3sDatastoreSettings,
) -> ProtocolK3sDatastoreReader:
    return InMemoryK3sDatastoreReader()


def _runtime_k3s_datastore_reader(
    settings: ModelK3sDatastoreSettings,
) -> ProtocolK3sDatastoreReader:
    return SshK3sDatastoreReader(
        settings.host_command, settings.unit, settings.database_path
    )


_K3S_DATASTORE_READERS: dict[
    str, Callable[[ModelK3sDatastoreSettings], ProtocolK3sDatastoreReader]
] = {
    "inmemory": _inmemory_k3s_datastore_reader,
    "runtime": _runtime_k3s_datastore_reader,
}


def build_k3s_datastore_reader(
    overlay: ModelLabAlarmOverlay, settings: ModelK3sDatastoreSettings
) -> ProtocolK3sDatastoreReader:
    """The reader of the overlay's backend: journalctl and stat through the overlay's prefix, fixtures in memory."""
    return _K3S_DATASTORE_READERS[overlay.bus.backend](settings)


def _inmemory_node_kubelet_reader(
    settings: ModelNodeUnreachableSettings,
) -> ProtocolNodeKubeletReader:
    return InMemoryNodeKubeletReader()


def _runtime_node_kubelet_reader(
    settings: ModelNodeUnreachableSettings,
) -> ProtocolNodeKubeletReader:
    return KubectlNodeKubeletReader()


_NODE_KUBELET_READERS: dict[
    str, Callable[[ModelNodeUnreachableSettings], ProtocolNodeKubeletReader]
] = {
    "inmemory": _inmemory_node_kubelet_reader,
    "runtime": _runtime_node_kubelet_reader,
}


def build_node_kubelet_reader(
    overlay: ModelLabAlarmOverlay, settings: ModelNodeUnreachableSettings
) -> ProtocolNodeKubeletReader:
    """The reader of the overlay's backend: kubectl through the overlay's prefix, fixtures in memory."""
    return _NODE_KUBELET_READERS[overlay.bus.backend](settings)


def _inmemory_house_route_sources(
    settings: ModelHouseRouteDriftSettings,
) -> tuple[
    ProtocolHouseRouteRowReader, ProtocolRouteLadderReader, ProtocolServedModelReader
]:
    return (
        InMemoryHouseRouteRowReader(),
        InMemoryRouteLadderReader(),
        InMemoryServedModelReader(),
    )


def _runtime_house_route_sources(
    settings: ModelHouseRouteDriftSettings,
) -> tuple[
    ProtocolHouseRouteRowReader, ProtocolRouteLadderReader, ProtocolServedModelReader
]:
    return (
        CommandHouseRouteRowReader(
            settings.rows_command, timeout_seconds=settings.timeout_seconds
        ),
        StoreRouteLadderReader(),
        HttpServedModelReader(),
    )


_HOUSE_ROUTE_SOURCES: dict[
    str,
    Callable[
        [ModelHouseRouteDriftSettings],
        tuple[
            ProtocolHouseRouteRowReader,
            ProtocolRouteLadderReader,
            ProtocolServedModelReader,
        ],
    ],
] = {
    "inmemory": _inmemory_house_route_sources,
    "runtime": _runtime_house_route_sources,
}


def _inmemory_idle_runner_ports(
    settings: ModelIdleRunnerSettings,
    lane: str,
) -> tuple[ProtocolRunnerReader, ProtocolQueuedJobReader]:
    return InMemoryFleetReader(), InMemoryQueuedJobReader(
        default=ModelQueuedJobsReading(jobs=(), truncated=False)
    )


def _runtime_idle_runner_ports(
    settings: ModelIdleRunnerSettings,
    lane: str,
) -> tuple[ProtocolRunnerReader, ProtocolQueuedJobReader]:
    return BusFleetReader(settings, lane), GatewayQueuedJobReader(
        settings, lambda: datetime.now(UTC)
    )


_IDLE_RUNNER_PORTS: dict[
    str,
    Callable[
        [ModelIdleRunnerSettings, str],
        tuple[ProtocolRunnerReader, ProtocolQueuedJobReader],
    ],
] = {
    "inmemory": _inmemory_idle_runner_ports,
    "runtime": _runtime_idle_runner_ports,
}


# ---------------------------------------------------------------------------
# Exit-code tables
# ---------------------------------------------------------------------------

_LANE_CENSUS_EXIT: dict[EnumLaneCensusOutcome, int] = {
    EnumLaneCensusOutcome.OK: 0,
    EnumLaneCensusOutcome.ALARM: 2,
    EnumLaneCensusOutcome.INDETERMINATE: 3,
}

_CONTAINER_RESTARTS_EXIT: dict[EnumContainerRestartsOutcome, int] = {
    EnumContainerRestartsOutcome.OK: 0,
    EnumContainerRestartsOutcome.ALARM: 2,
    EnumContainerRestartsOutcome.INDETERMINATE: 3,
}

_FAILED_JOBS_EXIT: dict[EnumFailedJobsOutcome, int] = {
    EnumFailedJobsOutcome.OK: 0,
    EnumFailedJobsOutcome.ALARM: 2,
    EnumFailedJobsOutcome.INDETERMINATE: 3,
}

_K3S_DATASTORE_EXIT: dict[EnumK3sDatastoreOutcome, int] = {
    EnumK3sDatastoreOutcome.OK: 0,
    EnumK3sDatastoreOutcome.ALARM: 2,
    EnumK3sDatastoreOutcome.INDETERMINATE: 3,
}

_NODE_UNREACHABLE_EXIT: dict[EnumNodeUnreachableOutcome, int] = {
    EnumNodeUnreachableOutcome.OK: 0,
    EnumNodeUnreachableOutcome.ALARM: 2,
    EnumNodeUnreachableOutcome.INDETERMINATE: 3,
}

_HOST_DOWN_EXIT: dict[EnumHostDownAlarmOutcome, int] = {
    EnumHostDownAlarmOutcome.OK: 0,
    EnumHostDownAlarmOutcome.ALARM: 2,
    EnumHostDownAlarmOutcome.INDETERMINATE: 3,
}

_LAB_PASS_RECEIPT_EXIT: dict[EnumLabPassReceiptOutcome, int] = {
    EnumLabPassReceiptOutcome.OK: 0,
    EnumLabPassReceiptOutcome.ALARM: 2,
    EnumLabPassReceiptOutcome.INDETERMINATE: 3,
}

_LOADED_CODE_SHA_EXIT: dict[EnumLoadedCodeShaOutcome, int] = {
    EnumLoadedCodeShaOutcome.READ: 0,
    EnumLoadedCodeShaOutcome.UNREAD: 3,
}

_STALE_INDETERMINATE_EXIT: dict[EnumStaleIndeterminateOutcome, int] = {
    EnumStaleIndeterminateOutcome.OK: 0,
    EnumStaleIndeterminateOutcome.ALARM: 2,
    EnumStaleIndeterminateOutcome.INDETERMINATE: 3,
}


# ---------------------------------------------------------------------------
# run_* functions
# ---------------------------------------------------------------------------


def run_lane_census(
    verb: str,
    fault: EnumLaneCensusFault,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerLaneCensus | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One lane-census tick."""
    settings = overlay.lane_census
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED lane_census: the overlay has no lane_census block; "
            "the other verbs do not need it\n"
        )
        return 1
    condition = EnumLaneCensusCondition(verb.replace("-probe", "").replace("-", "_"))
    write = not verb.endswith("-probe")
    if handler is None:
        handler = build_lane_census_handler(
            overlay, settings, condition, lambda: datetime.now(UTC)
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelLaneCensusCommand(
            correlation_id=f"lab-alarm-{verb.replace('-probe', '')}-{now}",
            write=write,
            fault=fault,
        )
    )
    for topic, body in lane_census_events_for(result, lane_census_load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"LANE-CENSUS condition={condition.value} outcome={result.outcome.value} "
        f"fault={result.fault.value} host={result.host} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if result.failure.startswith("record-unwritable"):
        return 4
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return 2
    return _LANE_CENSUS_EXIT[result.outcome]


def run_container_restarts(
    verb: str,
    fault: EnumContainerRestartsFault,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerContainerRestarts | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One container-restarts tick."""
    settings = overlay.container_restarts
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED container_restarts: the overlay has no container_restarts block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = build_container_restarts_handler(overlay, settings)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelContainerRestartsCommand(
            correlation_id=f"lab-alarm-container-restarts-{now}",
            write=not verb.endswith("-probe"),
            fault=fault,
        )
    )
    for topic, body in container_restarts_events_for(
        result, container_restarts_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"CONTAINER-RESTARTS outcome={result.outcome.value} fault={result.fault.value} "
        f"lane={result.census_lane} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    for reading in result.readings:
        out(f"CONTAINER {reading}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _CONTAINER_RESTARTS_EXIT[EnumContainerRestartsOutcome.ALARM]
    return _CONTAINER_RESTARTS_EXIT[result.outcome]


def run_failed_jobs(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerFailedJobs | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One failed-jobs tick."""
    settings = overlay.failed_jobs
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED failed_jobs: the overlay has no failed_jobs block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = HandlerFailedJobs(
            settings=settings,
            reader=build_failed_jobs_reader(overlay, settings),
            clock=lambda: datetime.now(UTC),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelFailedJobsCommand(
            correlation_id=f"lab-alarm-failed-jobs-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in failed_jobs_events_for(result, failed_jobs_load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"FAILED-JOBS outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    for reading in result.readings:
        out(f"NAMESPACE {reading}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _FAILED_JOBS_EXIT[EnumFailedJobsOutcome.ALARM]
    return _FAILED_JOBS_EXIT[result.outcome]


def run_k3s_datastore(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerK3sDatastore | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One k3s-datastore tick."""
    settings = overlay.k3s_datastore
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED k3s_datastore: the overlay has no k3s_datastore block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = HandlerK3sDatastore(
            settings=settings,
            reader=build_k3s_datastore_reader(overlay, settings),
            clock=lambda: datetime.now(UTC),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelK3sDatastoreCommand(
            correlation_id=f"lab-alarm-k3s-datastore-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in k3s_datastore_events_for(result, k3s_datastore_load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"K3S-DATASTORE outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _K3S_DATASTORE_EXIT[EnumK3sDatastoreOutcome.ALARM]
    return _K3S_DATASTORE_EXIT[result.outcome]


def run_node_unreachable(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerNodeUnreachable | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One node-unreachable tick."""
    settings = overlay.node_unreachable
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED node_unreachable: the overlay has no node_unreachable block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = HandlerNodeUnreachable(
            settings=settings,
            reader=build_node_kubelet_reader(overlay, settings),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelNodeUnreachableCommand(
            correlation_id=f"lab-alarm-node-unreachable-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in node_unreachable_events_for(
        result, node_unreachable_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"NODE-UNREACHABLE outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _NODE_UNREACHABLE_EXIT[EnumNodeUnreachableOutcome.ALARM]
    return _NODE_UNREACHABLE_EXIT[result.outcome]


def _inmemory_rollout_pod_reader() -> ProtocolRolloutPodReader:
    return InMemoryRolloutPodReader()


def _runtime_rollout_pod_reader() -> ProtocolRolloutPodReader:
    return KubectlRolloutPodReader()


_ROLLOUT_POD_READERS: dict[str, Callable[[], ProtocolRolloutPodReader]] = {
    "inmemory": _inmemory_rollout_pod_reader,
    "runtime": _runtime_rollout_pod_reader,
}


_ROLLOUT_NO_ROOM_EXIT: dict[EnumRolloutNoRoomOutcome, int] = {
    EnumRolloutNoRoomOutcome.OK: 0,
    EnumRolloutNoRoomOutcome.ALARM: 2,
    EnumRolloutNoRoomOutcome.INDETERMINATE: 3,
}


def run_rollout_no_room(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerRolloutNoRoom | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One rollout-no-room tick."""
    settings = overlay.rollout_no_room
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED rollout_no_room: the overlay has no rollout_no_room block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = HandlerRolloutNoRoom(
            settings=settings,
            reader=_ROLLOUT_POD_READERS[overlay.bus.backend](),
            clock=lambda: datetime.now(UTC),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelRolloutNoRoomCommand(
            correlation_id=f"lab-alarm-rollout-no-room-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in rollout_no_room_events_for(
        result, rollout_no_room_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"ROLLOUT-NO-ROOM outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _ROLLOUT_NO_ROOM_EXIT[EnumRolloutNoRoomOutcome.ALARM]
    return _ROLLOUT_NO_ROOM_EXIT[result.outcome]


def _no_fixture_host_table() -> ProtocolLabHostTable:
    raise OSError("no fixture host table")


def _inmemory_host_down_ports(
    settings: ModelHostDownAlarmSettings,
) -> tuple[
    Callable[[], ProtocolLabHostTable], ProtocolHostProber, ProtocolGrowthStreakStore
]:
    return _no_fixture_host_table, FakeHostProber({}), InMemoryGrowthStreaks()


def _runtime_host_down_ports(
    settings: ModelHostDownAlarmSettings,
) -> tuple[
    Callable[[], ProtocolLabHostTable], ProtocolHostProber, ProtocolGrowthStreakStore
]:
    return (
        load_host_table,
        TcpHostProber(),
        FileGrowthStreaks(
            resolve_state_path(
                settings.state_path, purpose="lab host-down failure store"
            )
        ),
    )


_HOST_DOWN_PORTS: dict[
    str,
    Callable[
        [ModelHostDownAlarmSettings],
        tuple[
            Callable[[], ProtocolLabHostTable],
            ProtocolHostProber,
            ProtocolGrowthStreakStore,
        ],
    ],
] = {
    "inmemory": _inmemory_host_down_ports,
    "runtime": _runtime_host_down_ports,
}


def run_host_down(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerHostDownAlarm | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One host-down tick, from whichever host runs it."""
    settings = overlay.host_down
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED host_down: the overlay has no host_down block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        table_source, prober, failures = _HOST_DOWN_PORTS[overlay.bus.backend](settings)
        handler = HandlerHostDownAlarm(
            settings=settings,
            table_source=table_source,
            prober=prober,
            compute=HandlerHostDown(),
            address_of=SshConfigAddress(settings.probe_timeout_seconds),
            failures=failures,
            delivery=_delivery_for(overlay),
            observer=socket.gethostname(),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelHostDownAlarmCommand(
            correlation_id=f"lab-alarm-host-down-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in host_down_events_for(result, host_down_load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"HOST-DOWN outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if result.failure:
        sys.stderr.write(f"LAB-ALARM-HOST-DOWN failure={result.failure}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _HOST_DOWN_EXIT[EnumHostDownAlarmOutcome.ALARM]
    return _HOST_DOWN_EXIT[result.outcome]


def _delegation_consumer_client_config(
    overlay: ModelLabAlarmOverlay, timeout_seconds: float
) -> Callable[[], Mapping[str, str]]:
    """The admin config: the overlay's address under runtime_admin, else the lane's declared broker and login."""

    def build() -> Mapping[str, str]:
        if overlay.bus.bootstrap_servers is not None:
            return {"bootstrap.servers": overlay.bus.bootstrap_servers}
        kwargs = lane_client_kwargs(overlay.bus.lane, int(timeout_seconds * 1000))
        keys = {
            "bootstrap_servers": "bootstrap.servers",
            "security_protocol": "security.protocol",
            "sasl_mechanism": "sasl.mechanism",
            "sasl_plain_username": "sasl.username",
            "sasl_plain_password": "sasl.password",
        }
        return {new: kwargs[old] for old, new in keys.items() if kwargs.get(old)}

    return build


def _inmemory_topic_consumers(
    overlay: ModelLabAlarmOverlay, timeout_seconds: float
) -> ProtocolTopicConsumerReader:
    return InMemoryTopicConsumers((), listed=0, unreadable="no broker in memory")


def _kafka_topic_consumers(
    overlay: ModelLabAlarmOverlay, timeout_seconds: float
) -> ProtocolTopicConsumerReader:
    return KafkaTopicConsumers(
        _delegation_consumer_client_config(overlay, timeout_seconds),
        timeout_seconds=timeout_seconds,
    )


_DELEGATION_CONSUMER_READERS: dict[
    str, Callable[[ModelLabAlarmOverlay, float], ProtocolTopicConsumerReader]
] = {
    "inmemory": _inmemory_topic_consumers,
    "runtime": _kafka_topic_consumers,
    "runtime_admin": _kafka_topic_consumers,
}


def run_delegation_consumer_live(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerDelegationConsumerLive | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One delegation-consumer-live tick; a verb ending -probe delivers nothing."""
    if handler is None:
        settings = delegation_consumer_live_load_settings()
        reader = _DELEGATION_CONSUMER_READERS[overlay.bus.backend](
            overlay, settings.timeout_seconds
        )
        handler = HandlerDelegationConsumerLive(
            settings=settings, reader=reader, delivery=_delivery_for(overlay)
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDelegationConsumerLiveCommand(
            correlation_id=f"lab-alarm-delegation-consumer-live-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in delegation_consumer_live_events_for(
        result, delegation_consumer_live_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"DELEGATION-CONSUMER-LIVE outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _DELEGATION_CONSUMER_EXIT[EnumDelegationConsumerLiveOutcome.ALARM]
    return _DELEGATION_CONSUMER_EXIT[result.outcome]


_DELEGATION_CONSUMER_EXIT = {
    EnumDelegationConsumerLiveOutcome.OK: 0,
    EnumDelegationConsumerLiveOutcome.ALARM: 2,
    EnumDelegationConsumerLiveOutcome.INDETERMINATE: 3,
}


def _inmemory_handoff_refusal_ports(
    overlay: ModelLabAlarmOverlay,
    settings: ModelHandoffRefusalUnansweredSettings,
) -> tuple[InMemoryHandoffRows, InMemoryOpenPrs]:
    return InMemoryHandoffRows(), InMemoryOpenPrs()


def _runtime_handoff_refusal_ports(
    overlay: ModelLabAlarmOverlay,
    settings: ModelHandoffRefusalUnansweredSettings,
) -> tuple[BusHandoffRows, GatewayOpenPrs]:
    client = HandlerGatewayReadClient(
        route=partial(route_gateway_read, settings.timeout_seconds)
    )
    return BusHandoffRows(overlay.bus.lane, settings), GatewayOpenPrs(settings, client)


_HANDOFF_REFUSAL_PORTS: dict[
    str,
    Callable[
        [ModelLabAlarmOverlay, ModelHandoffRefusalUnansweredSettings],
        tuple[
            InMemoryHandoffRows | BusHandoffRows,
            InMemoryOpenPrs | GatewayOpenPrs,
        ],
    ],
] = {
    "inmemory": _inmemory_handoff_refusal_ports,
    "runtime": _runtime_handoff_refusal_ports,
    "runtime_admin": _runtime_handoff_refusal_ports,
}


_HANDOFF_REFUSAL_EXIT: dict[EnumHandoffRefusalOutcome, int] = {
    EnumHandoffRefusalOutcome.OK: 0,
    EnumHandoffRefusalOutcome.ALARM: 2,
    EnumHandoffRefusalOutcome.INDETERMINATE: 3,
}


def run_handoff_refusal_unanswered(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerHandoffRefusalUnanswered | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One handoff-refusal-unanswered tick."""
    settings = overlay.handoff_refusal_unanswered
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED handoff_refusal_unanswered: the overlay has no "
            "handoff_refusal_unanswered block; the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        rows, prs = _HANDOFF_REFUSAL_PORTS[overlay.bus.backend](overlay, settings)
        handler = HandlerHandoffRefusalUnanswered(
            settings=settings,
            rows=rows,
            prs=prs,
            clock=lambda: datetime.now(UTC),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelHandoffRefusalCommand(
            correlation_id=f"lab-alarm-handoff-refusal-unanswered-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in handoff_refusal_events_for(
        result, handoff_refusal_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"HANDOFF-REFUSAL-UNANSWERED outcome={result.outcome.value} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"READING {result.evidence}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _HANDOFF_REFUSAL_EXIT[EnumHandoffRefusalOutcome.ALARM]
    return _HANDOFF_REFUSAL_EXIT[result.outcome]


_HOUSE_ROUTE_DRIFT_EXIT: dict[EnumHouseRouteDriftOutcome, int] = {
    EnumHouseRouteDriftOutcome.OK: 0,
    EnumHouseRouteDriftOutcome.ALARM: 2,
    EnumHouseRouteDriftOutcome.INDETERMINATE: 3,
}


def run_house_route_drift(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerHouseRouteDrift | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One house-route-drift tick."""
    settings = overlay.house_route_drift
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED house_route_drift: the overlay has no house_route_drift block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        rows, ladder, served = _HOUSE_ROUTE_SOURCES[overlay.bus.backend](settings)
        handler = HandlerHouseRouteDrift(
            rows=rows,
            ladder=ladder,
            served=served,
            delivery=_delivery_for(overlay),
            probe_timeout_seconds=settings.probe_timeout_seconds,
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelHouseRouteDriftCommand(
            correlation_id=f"lab-alarm-house-route-drift-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    # The topics are the node contract's own block, which the failed-jobs loader reads whole.
    for topic, body in house_route_drift_events_for(result, failed_jobs_load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"HOUSE-ROUTE-DRIFT outcome={result.outcome.value} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    out(f"EVIDENCE {result.evidence}\n")
    for reading in result.readings:
        out(f"ROUTE {reading}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _HOUSE_ROUTE_DRIFT_EXIT[EnumHouseRouteDriftOutcome.ALARM]
    return _HOUSE_ROUTE_DRIFT_EXIT[result.outcome]


_IDLE_RUNNER_EXIT: dict[EnumIdleRunnerOutcome, int] = {
    EnumIdleRunnerOutcome.OK: 0,
    EnumIdleRunnerOutcome.ALARM: 2,
    EnumIdleRunnerOutcome.INDETERMINATE: 3,
}


def run_idle_runner_waiting_job(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerIdleRunnerWaitingJob | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One idle-runner tick; a writing run appends its reading to the verdict record."""
    settings = overlay.idle_runner_waiting_job
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED idle_runner_waiting_job: the overlay has no "
            "idle_runner_waiting_job block; the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        runners, jobs = _IDLE_RUNNER_PORTS[overlay.bus.backend](
            settings, overlay.bus.lane
        )
        handler = HandlerIdleRunnerWaitingJob(
            settings=settings,
            runners=runners,
            jobs=jobs,
            clock=lambda: datetime.now(UTC),
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    write = not verb.endswith("-probe")
    result = handler.handle(
        ModelIdleRunnerCommand(
            correlation_id=f"lab-alarm-idle-runner-waiting-job-{now}", write=write
        )
    )
    for topic, body in idle_runner_events_for(result, idle_runner_load_topics()):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"IDLE-RUNNER-WAITING-JOB outcome={result.outcome.value} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for reading in result.readings:
        out(f"LABEL {reading}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    records = _records_for(overlay) if write else None
    if records is not None:
        try:
            records.append(
                {
                    "finished_at": now,
                    "reports": [
                        {
                            "condition": "idle_runner_waiting_job",
                            "outcome": result.outcome.value,
                            "evidence": result.evidence,
                        }
                    ],
                }
            )
        except RunRecordUnwritableError:
            return 4
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return _IDLE_RUNNER_EXIT[EnumIdleRunnerOutcome.ALARM]
    return _IDLE_RUNNER_EXIT[result.outcome]


def run_lab_pass_receipt(
    verb: str,
    fault: EnumLabPassReceiptFault,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerLabPassReceipt | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One lab-pass-receipt tick."""
    settings = overlay.lab_pass_receipt
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED lab_pass_receipt: the overlay has no lab_pass_receipt block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = build_lab_pass_receipt_handler(
            overlay, settings, lambda: datetime.now(UTC)
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelLabPassReceiptCommand(
            correlation_id=f"lab-alarm-{verb.replace('-probe', '')}-{now}",
            write=not verb.endswith("-probe"),
            fault=fault,
        )
    )
    for topic, body in lab_pass_receipt_events_for(
        result, lab_pass_receipt_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"LAB-PASS-RECEIPT sha={result.sha} surface={result.surface} "
        f"outcome={result.outcome.value} fault={result.fault.value} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return 2
    return _LAB_PASS_RECEIPT_EXIT[result.outcome]


def run_loaded_code_sha(
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerLoadedCodeSha | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One loaded-code-sha read; it never alarms and never delivers, so it keeps no fault and no probe form."""
    settings = overlay.lab_pass_receipt
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED loaded_code_sha: the overlay has no lab_pass_receipt block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = build_loaded_code_sha_handler(
            overlay, settings, lambda: datetime.now(UTC)
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelLoadedCodeShaRequest(correlation_id=f"lab-alarm-loaded-code-sha-{now}")
    )
    for topic, body in loaded_code_sha_events_for(
        result, loaded_code_sha_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"LOADED-CODE-SHA sha={result.sha or 'none'} "
        f"surface={result.surface or 'none'} outcome={result.outcome.value}\n"
    )
    return _LOADED_CODE_SHA_EXIT[result.outcome]


def run_stale_indeterminate(
    verb: str,
    fault: EnumStaleIndeterminateFault,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerStaleIndeterminate | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One stale-indeterminate tick."""
    settings = overlay.stale_indeterminate
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED stale_indeterminate: the overlay has no stale_indeterminate block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = build_stale_indeterminate_handler(
            overlay, settings, lambda: datetime.now(UTC)
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelStaleIndeterminateCommand(
            correlation_id=f"lab-alarm-{verb.replace('-probe', '')}-{now}",
            write=not verb.endswith("-probe"),
            fault=fault,
        )
    )
    for topic, body in stale_indeterminate_events_for(
        result, stale_indeterminate_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"STALE-INDETERMINATE conditions={','.join(result.conditions)} "
        f"outcome={result.outcome.value} fault={result.fault.value} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return 2
    return _STALE_INDETERMINATE_EXIT[result.outcome]


def _runtime_dev_image_stale_ports(
    overlay: ModelLabAlarmOverlay, settings: ModelOnexDevImageStaleSettings
) -> tuple[ProtocolDevImageSource, ProtocolGrowthStreakStore]:
    return (
        SshDevImageSource(
            settings.host_command,
            settings.namespace,
            settings.workload_selector,
            settings.registry_tags_url,
            settings.clone_path,
            settings.branch,
            settings.timeout_seconds,
        ),
        FileGrowthStreaks(Path(settings.persistence.streak_path)),
    )


def _inmemory_dev_image_stale_ports(
    overlay: ModelLabAlarmOverlay, settings: ModelOnexDevImageStaleSettings
) -> tuple[ProtocolDevImageSource, ProtocolGrowthStreakStore]:
    return InMemoryDevImageSource(unreadable="workloads"), InMemoryGrowthStreaks()


_DEV_IMAGE_STALE_PORT_BUILDERS: dict[
    str,
    Callable[
        [ModelLabAlarmOverlay, ModelOnexDevImageStaleSettings],
        tuple[ProtocolDevImageSource, ProtocolGrowthStreakStore],
    ],
] = {
    "inmemory": _inmemory_dev_image_stale_ports,
    "runtime": _runtime_dev_image_stale_ports,
}


def build_onex_dev_image_stale_ports(
    overlay: ModelLabAlarmOverlay, settings: ModelOnexDevImageStaleSettings
) -> tuple[ProtocolDevImageSource, ProtocolGrowthStreakStore]:
    """The dev-image-stale ports wired to the overlay's backend: the host-command source on the runtime backend, fixtures in memory."""
    return _DEV_IMAGE_STALE_PORT_BUILDERS[overlay.bus.backend](overlay, settings)


def run_onex_dev_image_stale(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerOnexDevImageStale | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One dev-image-stale tick; the probe form keeps no streak and delivers nothing."""
    settings = overlay.onex_dev_image_stale
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED onex_dev_image_stale: the overlay has no onex_dev_image_stale block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        source, streaks = build_onex_dev_image_stale_ports(overlay, settings)
        handler = HandlerOnexDevImageStale(
            settings=settings,
            source=source,
            streaks=streaks,
            delivery=_delivery_for(overlay),
            clock=lambda: datetime.now(UTC),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelOnexDevImageStaleCommand(
            correlation_id=f"lab-alarm-dev-image-stale-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in onex_dev_image_stale_events_for(
        result, onex_dev_image_stale_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"DEV-IMAGE-STALE outcome={result.outcome.value} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for reading in result.readings:
        out(f"READING {reading}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return 2
    return _ONEX_DEV_IMAGE_STALE_EXIT[result.outcome]


_ONEX_DEV_IMAGE_STALE_EXIT: dict[EnumOnexDevImageStaleOutcome, int] = {
    EnumOnexDevImageStaleOutcome.OK: 0,
    EnumOnexDevImageStaleOutcome.ALARM: 2,
    EnumOnexDevImageStaleOutcome.INDETERMINATE: 3,
}


def _runtime_hygiene_ports(
    overlay: ModelLabAlarmOverlay, settings: ModelHygieneLastRunStaleSettings
) -> tuple[ProtocolHygieneLastRunSource, ProtocolGrowthStreakStore]:
    return (
        SshHygieneLastRunSource(
            settings.hosts, settings.evidence_file, settings.timeout_seconds
        ),
        FileGrowthStreaks(Path(settings.persistence.streak_path)),
    )


def _inmemory_hygiene_ports(
    overlay: ModelLabAlarmOverlay, settings: ModelHygieneLastRunStaleSettings
) -> tuple[ProtocolHygieneLastRunSource, ProtocolGrowthStreakStore]:
    return (
        InMemoryHygieneLastRunSource(
            unreachable={host.name: "injected: unreachable" for host in settings.hosts}
        ),
        InMemoryGrowthStreaks(),
    )


_HYGIENE_PORT_BUILDERS: dict[
    str,
    Callable[
        [ModelLabAlarmOverlay, ModelHygieneLastRunStaleSettings],
        tuple[ProtocolHygieneLastRunSource, ProtocolGrowthStreakStore],
    ],
] = {
    "inmemory": _inmemory_hygiene_ports,
    "runtime": _runtime_hygiene_ports,
}


def build_hygiene_last_run_stale_ports(
    overlay: ModelLabAlarmOverlay, settings: ModelHygieneLastRunStaleSettings
) -> tuple[ProtocolHygieneLastRunSource, ProtocolGrowthStreakStore]:
    """The hygiene-last-run ports wired to the overlay's backend: the host-command source on the runtime backend, fixtures in memory."""
    return _HYGIENE_PORT_BUILDERS[overlay.bus.backend](overlay, settings)


def run_hygiene_last_run_stale(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerHygieneLastRunStale | None = None,
    out: Callable[[str], object] = sys.stdout.write,
) -> int:
    """One hygiene-last-run-stale tick; the probe form keeps no streak and delivers nothing."""
    settings = overlay.hygiene_last_run_stale
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED hygiene_last_run_stale: the overlay has no hygiene_last_run_stale block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        source, streaks = build_hygiene_last_run_stale_ports(overlay, settings)
        handler = HandlerHygieneLastRunStale(
            settings=settings,
            source=source,
            streaks=streaks,
            delivery=_delivery_for(overlay),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelHygieneLastRunStaleCommand(
            correlation_id=f"lab-alarm-hygiene-last-run-stale-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in hygiene_last_run_stale_events_for(
        result, hygiene_last_run_stale_load_topics()
    ):
        out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    out(
        f"HYGIENE-LAST-RUN-STALE outcome={result.outcome.value} "
        f"alarms={len(result.alarms)} reasons={','.join(result.reasons) or 'none'}\n"
    )
    for reading in result.readings:
        out(f"READING {reading}\n")
    for alarm in result.alarms:
        out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return 2
    return _HYGIENE_LAST_RUN_STALE_EXIT[result.outcome]


_HYGIENE_LAST_RUN_STALE_EXIT: dict[EnumHygieneLastRunStaleOutcome, int] = {
    EnumHygieneLastRunStaleOutcome.OK: 0,
    EnumHygieneLastRunStaleOutcome.ALARM: 2,
    EnumHygieneLastRunStaleOutcome.INDETERMINATE: 3,
}


# ---------------------------------------------------------------------------
# CLI verb table and parser registration
# ---------------------------------------------------------------------------

CONDITION_VERBS: tuple[str, ...] = (
    "lane-drift",
    "lane-drift-probe",
    "container-unhealthy",
    "container-unhealthy-probe",
    "lab-pass-receipt",
    "lab-pass-receipt-probe",
    "stale-indeterminate",
    "stale-indeterminate-probe",
    "loaded-code-sha",
    "container-restarts",
    "container-restarts-probe",
    "failed-jobs",
    "failed-jobs-probe",
    "db-standby",
    "db-standby-probe",
    "k3s-datastore",
    "k3s-datastore-probe",
    "node-unreachable",
    "node-unreachable-probe",
    "rollout-no-room",
    "rollout-no-room-probe",
    "deployment-not-ready",
    "deployment-not-ready-probe",
    "host-down",
    "host-down-probe",
    "delegation-consumer-live",
    "delegation-consumer-live-probe",
    "handoff-refusal-unanswered",
    "handoff-refusal-unanswered-probe",
    "house-route-drift",
    "house-route-drift-probe",
    "idle-runner-waiting-job",
    "idle-runner-waiting-job-probe",
    "dev-image-stale",
    "dev-image-stale-probe",
    "hygiene-last-run-stale",
    "hygiene-last-run-stale-probe",
    "delegation-queue-wait",
    "delegation-queue-wait-probe",
    "delegation-check-tenant-failing",
    "delegation-check-tenant-failing-probe",
)

_FAULT_ENUMS: dict[
    str,
    type[EnumLaneCensusFault]
    | type[EnumLabPassReceiptFault]
    | type[EnumStaleIndeterminateFault]
    | type[EnumContainerRestartsFault],
] = {
    "lane-drift": EnumLaneCensusFault,
    "container-unhealthy": EnumLaneCensusFault,
    "lab-pass-receipt": EnumLabPassReceiptFault,
    "stale-indeterminate": EnumStaleIndeterminateFault,
    "container-restarts": EnumContainerRestartsFault,
}


def add_condition_parsers(
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register the nine condition subparsers on the CLI subparser action."""
    for base in (
        "lane-drift",
        "container-unhealthy",
        "lab-pass-receipt",
        "stale-indeterminate",
        "container-restarts",
    ):
        fault_enum = _FAULT_ENUMS[base]
        choices = [f.value for f in fault_enum]
        sub.add_parser(f"{base}", help=f"Run the {base} condition")
        sub.add_parser(f"{base}-probe", help=f"Probe the {base} condition")
        # Attach --fault to both the base and probe subparsers
        for verb in (f"{base}", f"{base}-probe"):
            parser = sub.choices[verb]
            parser.add_argument(
                "--fault",
                choices=choices,
                default="none",
                help="Fault to inject for this tick",
            )
    # The dev-image-stale condition has no fault to inject: its drill is the overlay's own bounds.
    for verb in ("dev-image-stale", "dev-image-stale-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("failed-jobs", "failed-jobs-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("db-standby", "db-standby-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("k3s-datastore", "k3s-datastore-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("delegation-consumer-live", "delegation-consumer-live-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("node-unreachable", "node-unreachable-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("rollout-no-room", "rollout-no-room-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("deployment-not-ready", "deployment-not-ready-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("host-down", "host-down-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("handoff-refusal-unanswered", "handoff-refusal-unanswered-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("house-route-drift", "house-route-drift-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("idle-runner-waiting-job", "idle-runner-waiting-job-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("hygiene-last-run-stale", "hygiene-last-run-stale-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in ("delegation-queue-wait", "delegation-queue-wait-probe"):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    for verb in (
        "delegation-check-tenant-failing",
        "delegation-check-tenant-failing-probe",
    ):
        sub.add_parser(verb, help=f"Run the {verb} condition").set_defaults(
            fault="none"
        )
    # The loaded-code-sha read only reads: no probe form and no --fault to inject
    sub.add_parser(
        "loaded-code-sha", help="Read the sha the lane's deploy agent has loaded"
    )
    sub.choices["loaded-code-sha"].set_defaults(fault="none")


def run_condition_verb(
    verb: str,
    fault_value: str,
    *,
    overlay: ModelLabAlarmOverlay,
) -> int:
    """Dispatch a condition verb to its run_* function."""
    base = verb.replace("-probe", "")
    if base == "lane-drift" or base == "container-unhealthy":
        return run_lane_census(verb, EnumLaneCensusFault(fault_value), overlay=overlay)
    if base == "lab-pass-receipt":
        return run_lab_pass_receipt(
            verb, EnumLabPassReceiptFault(fault_value), overlay=overlay
        )
    if base == "stale-indeterminate":
        return run_stale_indeterminate(
            verb, EnumStaleIndeterminateFault(fault_value), overlay=overlay
        )
    if base == "dev-image-stale":
        return run_onex_dev_image_stale(verb, overlay=overlay)
    if base == "hygiene-last-run-stale":
        return run_hygiene_last_run_stale(verb, overlay=overlay)
    if base == "delegation-queue-wait":
        return run_delegation_queue_wait(verb, overlay=overlay)
    if base == "delegation-check-tenant-failing":
        return run_delegation_check_tenant_failing(verb, overlay=overlay)
    if base == "failed-jobs":
        return run_failed_jobs(verb, overlay=overlay)
    if base == "db-standby":
        return journal_exit(
            verb,
            run_db_standby(
                verb,
                ports=db_standby_ports(overlay),
                delivery=_delivery_for(overlay),
            ),
            overlay=overlay,
        )
    if base == "k3s-datastore":
        return run_k3s_datastore(verb, overlay=overlay)
    if base == "delegation-consumer-live":
        return journal_exit(
            verb,
            run_delegation_consumer_live(verb, overlay=overlay),
            overlay=overlay,
        )
    if base == "node-unreachable":
        return run_node_unreachable(verb, overlay=overlay)
    if base == "rollout-no-room":
        return run_rollout_no_room(verb, overlay=overlay)
    if base == "deployment-not-ready":
        return run_deployment_not_ready(verb, overlay=overlay)
    if base == "host-down":
        return run_host_down(verb, overlay=overlay)
    if base == "handoff-refusal-unanswered":
        return run_handoff_refusal_unanswered(verb, overlay=overlay)
    if base == "house-route-drift":
        return run_house_route_drift(verb, overlay=overlay)
    if base == "idle-runner-waiting-job":
        return run_idle_runner_waiting_job(verb, overlay=overlay)
    if base == "loaded-code-sha":
        return run_loaded_code_sha(overlay=overlay)
    if base == "container-restarts":
        return run_container_restarts(
            verb, EnumContainerRestartsFault(fault_value), overlay=overlay
        )
    sys.stderr.write(f"LAB-ALARM-REFUSED {verb}: unknown condition verb\n")
    return 1


# ---------------------------------------------------------------------------
# Delegation queue wait
# ---------------------------------------------------------------------------


def _runtime_delegation_receipts(
    settings: ModelDelegationQueueWaitSettings,
) -> ProtocolDelegationReceiptSource:
    return FileDelegationReceiptSource(settings.runs_dir)


def _inmemory_delegation_receipts(
    settings: ModelDelegationQueueWaitSettings,
) -> ProtocolDelegationReceiptSource:
    return InMemoryDelegationReceiptSource(unreadable="no fixture receipts")


_DELEGATION_RECEIPT_SOURCES: dict[
    str,
    Callable[[ModelDelegationQueueWaitSettings], ProtocolDelegationReceiptSource],
] = {
    "inmemory": _inmemory_delegation_receipts,
    "runtime": _runtime_delegation_receipts,
}


def _projection_api_url() -> str:
    """The projection address the settings store holds for the pull request state reader; no file is read."""
    return load_store_setting(
        "node_pr_state_read_effect", ModelPrStateReadOverlay
    ).projection_api_url


def _runtime_delegation_pickup(
    settings: ModelDelegationQueueWaitSettings,
) -> ProtocolDelegationPickupSource | None:
    bounds = settings.pickup_wait
    if bounds is None:
        return None
    return HttpDelegationPickupSource(
        url_reader=_projection_api_url,
        exposure=load_pickup_exposure(),
        tenant=bounds.tenant,
        timeout_seconds=bounds.timeout_seconds,
    )


def _inmemory_delegation_pickup(
    settings: ModelDelegationQueueWaitSettings,
) -> ProtocolDelegationPickupSource | None:
    return InMemoryDelegationPickupSource(unreadable="no fixture runs")


_DELEGATION_PICKUP_SOURCES: dict[
    str,
    Callable[[ModelDelegationQueueWaitSettings], ProtocolDelegationPickupSource | None],
] = {
    "inmemory": _inmemory_delegation_pickup,
    "runtime": _runtime_delegation_pickup,
}


_DELEGATION_QUEUE_WAIT_EXIT: dict[EnumDelegationQueueWaitOutcome, int] = {
    EnumDelegationQueueWaitOutcome.OK: 0,
    EnumDelegationQueueWaitOutcome.NO_EVIDENCE: 0,
    EnumDelegationQueueWaitOutcome.ALARM: 2,
    EnumDelegationQueueWaitOutcome.INDETERMINATE: 3,
}


def run_delegation_queue_wait(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay,
    handler: HandlerDelegationQueueWait | None = None,
    out: Callable[[str], object] | None = None,
) -> int:
    """One delegation-queue-wait tick; the probe form records and delivers nothing."""
    write_out = out or sys.stdout.write
    settings = overlay.delegation_queue_wait
    if settings is None:
        sys.stderr.write(
            "LAB-ALARM-REFUSED delegation_queue_wait: the overlay has no delegation_queue_wait block; "
            "the other verbs do not need it\n"
        )
        return 1
    if handler is None:
        handler = HandlerDelegationQueueWait(
            settings=settings,
            source=_DELEGATION_RECEIPT_SOURCES[overlay.bus.backend](settings),
            records=_records_for(overlay),
            pickup=_DELEGATION_PICKUP_SOURCES[overlay.bus.backend](settings),
            delivery=_delivery_for(overlay),
            clock=lambda: datetime.now(UTC),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDelegationQueueWaitCommand(
            correlation_id=f"lab-alarm-delegation-queue-wait-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in delegation_queue_wait_events_for(
        result, delegation_queue_wait_load_topics()
    ):
        write_out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    write_out(
        f"DELEGATION-QUEUE-WAIT outcome={result.outcome.value} "
        f"evaluated={result.evaluated} unmeasured={result.unmeasured} "
        f"unreadable={result.unreadable} alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    write_out(
        f"PICKUP-WAIT reading={result.pickup_reading.value} {result.pickup_evidence}\n"
    )
    for alarm in result.alarms:
        write_out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        write_out(f"DELIVERY {entry}\n")
    if "record-unwritable" in result.failure:
        return 4
    if "delivery-failed" in result.failure or "delivery-unavailable" in result.failure:
        return 2
    return _DELEGATION_QUEUE_WAIT_EXIT[result.outcome]


# ---------------------------------------------------------------------------
# Delegation check tenant failing
# ---------------------------------------------------------------------------


_DELEGATION_CHECK_TENANT_EXIT = {
    "OK": 0,
    "ALARM": 2,
    "INDETERMINATE": 3,
}


def run_delegation_check_tenant_failing(
    verb: str,
    *,
    overlay: ModelLabAlarmOverlay | None = None,
    handler: HandlerDelegationCheckTenantFailing | None = None,
    out: Callable[[str], object] | None = None,
) -> int:
    """One delegation-check-tenant-failing tick; the probe form delivers nothing."""
    write_out = out or sys.stdout.write
    if handler is None:
        settings = (
            overlay.delegation_check_tenant_failing if overlay is not None else None
        )
        if settings is None or overlay is None or overlay.bus.backend != "runtime":
            sys.stderr.write(
                "LAB-ALARM-REFUSED delegation_check_tenant_failing: the overlay has no "
                "delegation_check_tenant_failing block or its bus backend is not runtime, "
                "so there is no projection to read\n"
            )
            return 1
        rules = delegation_check_tenant_failing_load_rules()
        handler = HandlerDelegationCheckTenantFailing(
            rules=rules,
            sources={
                tenant: HttpDelegationPickupSource(
                    url_reader=_projection_api_url,
                    exposure=load_pickup_exposure(),
                    tenant=tenant,
                    timeout_seconds=rules.timeout_seconds,
                )
                for tenant in settings.tenants
            },
            delivery=_delivery_for(overlay),
            clock=lambda: datetime.now(UTC),
        )
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    result = handler.handle(
        ModelDelegationCheckTenantCommand(
            correlation_id=f"lab-alarm-delegation-check-tenant-failing-{now}",
            write=not verb.endswith("-probe"),
        )
    )
    for topic, body in delegation_check_tenant_failing_events_for(
        result, delegation_check_tenant_failing_load_topics()
    ):
        write_out(f"EVENT topic={topic} correlation_id={body['correlation_id']}\n")
    write_out(
        f"DELEGATION-CHECK-TENANT-FAILING outcome={result.outcome.value} "
        f"alarms={len(result.alarms)} "
        f"reasons={','.join(result.reasons) or 'none'}\n"
    )
    for alarm in result.alarms:
        write_out(f"ALARM {alarm}\n")
    for entry in result.delivery:
        write_out(f"DELIVERY {entry}\n")
    if "delivery-failed" in result.failure:
        return 2
    return _DELEGATION_CHECK_TENANT_EXIT[result.outcome.value]


# ---------------------------------------------------------------------------
# Journaling for pre-existing verbs
# ---------------------------------------------------------------------------

JOURNALED_EXIT_VERBS: tuple[str, ...] = (
    "dev-tag-heartbeat",
    "delegation-chain-canary",
    "delegation-consumer-live",
    "work-ledger-projection-stale",
    "db-standby",
)

_OUTCOME_BY_EXIT: dict[int, str] = {
    0: "OK",
    2: "ALARM",
    3: "INDETERMINATE",
}


def journal_exit(
    verb: str,
    exit_code: int,
    *,
    overlay: ModelLabAlarmOverlay,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Append a verdict-record entry for journaled verbs that finished cleanly."""
    if verb not in JOURNALED_EXIT_VERBS:
        return exit_code
    if overlay.verdict_record is None:
        return exit_code
    if exit_code not in _OUTCOME_BY_EXIT:
        return exit_code
    record = FileRunRecords(Path(overlay.verdict_record.path))
    entry = {
        "finished_at": clock().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reports": [
            {
                "condition": verb.replace("-", "_"),
                "outcome": _OUTCOME_BY_EXIT[exit_code],
                "evidence": f"exit code {exit_code}",
            }
        ],
    }
    try:
        record.append(entry)
    except RunRecordUnwritableError:
        return 4
    return exit_code
