# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the Temporal ready-edge activity to the dev runtime and lab alarm delivery."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError

from omnimarket.handlers.lab_rollout_decision import parse_build_tag
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.temporal_run_bounds import DEFAULT_EXECUTION_TIMEOUT
from omnimarket.nodes.node_dev_deploy_reading_effect.adapters.adapter_lab_facts import (
    Runner,
    run_process,
)
from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
    load_overlay as load_dev_deploy_overlay,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import load_overlay
from omnimarket.nodes.node_lab_alarm_deliver_effect.runtime_lab_alarm_deliver import (
    build_handler as build_delivery_handler,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_runner_read_ready_edge import (
    HandlerRunnerReadReadyEdge,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.temporal_ready_edge import (
    READY_ACTIVITY_NAME,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.temporal_runner_read import (
    WORKFLOW_NAME,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
    ModelRunnerReadPlan,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read_ready_edge import (
    ModelRunnerReadReadyEdge,
    ModelRunnerReadReadyRequest,
    ModelRunnerReadReadySettings,
    ModelRunnerReadReadyState,
    ModelRuntimeReadySnapshot,
)

logger = logging.getLogger(__name__)


def _owned_by(pod: Mapping[str, Any], deployment: str) -> bool:
    """A pod of the deployment: its ReplicaSet owner is named ``<deployment>-<hash>``.

    The hash holds no dash, so a sibling deployment such as ``<deployment>-effects`` is not matched.
    """
    pattern = re.compile(rf"^{re.escape(deployment)}-[a-z0-9]+$")
    owners = pod.get("metadata", {}).get("ownerReferences") or []
    return any(pattern.match(str(owner.get("name", ""))) for owner in owners)


def read_dev_runtime(
    settings: ModelRunnerReadReadySettings,
    environ: Mapping[str, str],
    run: Runner = run_process,
) -> ModelRuntimeReadySnapshot:
    """Read the dev runtime's boot, readiness and build time from the Kubernetes dev deployment.

    One read-only ``kubectl get pods -n <namespace> -o json`` through the dev deploy overlay's
    read-only kubectl command (modelled on ``OnexDevDeploySource``). The newest pod the deployment
    owns supplies all three facts: its start time is the boot, its Ready condition is readiness, and
    the image tag's build stamp is the build time. No ssh or docker read is made.
    """
    agent = load_dev_deploy_overlay(environ).deploy_agent
    if not (agent.kubectl_command and agent.namespace and agent.deployment):
        raise ValueError("the overlay names no namespace reader")
    done = run(
        [*agent.kubectl_command, "-n", agent.namespace, "get", "pods", "-o", "json"],
        None,
        agent.timeout_seconds,
    )
    if done.returncode:
        raise ValueError(f"kubectl exited {done.returncode}")
    pods = [
        pod
        for pod in json.loads(done.stdout.decode()).get("items", [])
        if _owned_by(pod, agent.deployment) and pod.get("status", {}).get("startTime")
    ]
    if not pods:
        raise ValueError("the dev deployment has no pod")
    newest = max(
        pods, key=lambda pod: datetime.fromisoformat(pod["status"]["startTime"])
    )
    image = newest["spec"]["containers"][0]["image"]
    parsed = parse_build_tag(image.rsplit(":", 1)[1] if ":" in image else image)
    if parsed is None:
        raise ValueError("the dev runtime's image tag has no build time")
    conditions = newest["status"].get("conditions") or []
    return ModelRuntimeReadySnapshot(
        started_at=datetime.fromisoformat(newest["status"]["startTime"]),
        built_at=parsed[0],
        ready=any(
            c.get("type") == "Ready" and c.get("status") == "True" for c in conditions
        ),
    )


class ReadyEdgeActivities:
    """The existing worker executes these operations under the schedule's overlap policy."""

    def __init__(
        self,
        client: Client,
        plan: ModelRunnerReadPlan,
        settings: ModelRunnerReadReadySettings,
        *,
        task_queue: str,
        workflow_id_prefix: str,
        home: Path,
    ) -> None:
        self._client = client
        self._plan = plan
        self._settings = settings
        self._task_queue = task_queue
        self._workflow_id_prefix = workflow_id_prefix
        self._home = home
        self._rpc_timeout = timedelta(seconds=settings.probe_timeout_seconds)
        self._handler = HandlerRunnerReadReadyEdge(
            start=self._start_read,
            completed_at=self._read_completed_at,
            deliver=self._deliver,
            idle_bound=timedelta(seconds=settings.idle_bound_seconds),
        )

    def _read_id(self, edge: ModelRunnerReadReadyEdge) -> str:
        boot = edge.started_at.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        return f"{self._workflow_id_prefix}-ready-{boot}"

    async def _start_read(self, edge: ModelRunnerReadReadyEdge) -> None:
        plan = self._plan.model_copy(
            update={"previous_build_at": edge.previous_build_at}
        )
        try:
            await self._client.start_workflow(
                WORKFLOW_NAME,
                plan.model_dump_json(),
                id=self._read_id(edge),
                task_queue=self._task_queue,
                execution_timeout=DEFAULT_EXECUTION_TIMEOUT,
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                rpc_timeout=self._rpc_timeout,
            )
        except WorkflowAlreadyStartedError:
            # Replaying a partially completed clock tick finds the same read, even if
            # that read finished before the schedule saved that tick's result.
            return

    async def _read_completed_at(
        self, edge: ModelRunnerReadReadyEdge
    ) -> datetime | None:
        execution = await self._client.get_workflow_handle(
            self._read_id(edge)
        ).describe(rpc_timeout=self._rpc_timeout)
        if execution.status is not WorkflowExecutionStatus.COMPLETED:
            return None
        return execution.close_time

    async def _deliver(self, request: ModelLabAlarmDeliveryRequest) -> bool:
        def send() -> bool:
            overlay = load_overlay().model_copy(
                update={
                    "state_path": str(self._home / self._settings.alarm_state_relpath)
                }
            )
            result = build_delivery_handler(overlay).handle(request)
            if result.outcome is EnumDeliveryOutcome.FAILED:
                logger.error("Lab alarm delivery failed for %s", request.condition)
                # The lab alarm persists raised episodes and pending ledger writes
                # even when delivery fails. Keep trying recovery if its post failed.
                if request.outcome is EnumDeliveryCondition.OK:
                    return False
            return result.state_kept

        try:
            return await asyncio.to_thread(send)
        except (OSError, NodeOverlayError) as exc:
            logger.error("Lab alarm is unavailable: %s", type(exc).__name__)
            return False

    @activity.defn(name=READY_ACTIVITY_NAME)
    async def tick(self, state_json: str | None) -> str:
        previous = json.loads(state_json) if state_json is not None else {}
        state = (
            ModelRunnerReadReadyState.model_validate(previous)
            if isinstance(previous, dict) and "state_schema" in previous
            else None
        )
        snapshot = None
        unread_error = None
        try:
            snapshot = await asyncio.to_thread(
                read_dev_runtime, self._settings, os.environ
            )
        except (
            NodeOverlayError,
            OSError,
            subprocess.SubprocessError,
            ValueError,
            KeyError,
            IndexError,
        ) as exc:
            unread_error = type(exc).__name__
            logger.warning("Dev runtime readiness sample unread: %s", unread_error)
        result = await self._handler.handle(
            ModelRunnerReadReadyRequest(
                state=state,
                snapshot=snapshot,
                now=datetime.now(UTC),
                unread_error=unread_error,
            )
        )
        return result.model_dump_json()
