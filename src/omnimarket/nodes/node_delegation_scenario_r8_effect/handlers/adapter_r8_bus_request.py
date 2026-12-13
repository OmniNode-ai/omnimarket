# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The production bus request of scenario R8's tenant reads (OMN-23822).

The lane publishes a tenant read command and waits for the node's terminal over the
bus the contract names. The topics come from the tenant node's contract, so no topic
is hard-coded here; the bus and lane come from the overlay, and the workspace root from
the environment variable the contract names.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from omnibase_infra.errors import InfraConnectionError, InfraTimeoutError

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.scm.handler_scm_consumer_diagnostics import (
    diagnose_scm_timeout,
)
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.scm.scm_cli import _open_bus
from omnimarket.models.model_delegation_scenario_settings import (
    ModelScenarioTenantReadOverlay,
)
from omnimarket.models.model_tenant_read_bus import (
    EnumTenantReadKind,
    ModelTenantReadCommand,
)
from omnimarket.models.scm import ModelScmTerminal, ModelScmTopics
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers.adapter_r8_lane import (
    BusRequest,
    ModelTenantReadAnswer,
)

#: A tenant read is repeated when its terminal does not come in time: the dev runtime's consumers leave their groups while it
#: redeploys, and a command sent into that gap is answered minutes late (h053 reads 2026-12-09: 60 s to 4396 s). The read
#: changes nothing, so a repeat is safe. Between attempts the request waits for the responders to be back.
READ_RETRIES = 2
RESPONDER_POLL_SECONDS = 5.0
RESPONDER_POLLS = 60


def no_terminal_detail(exc: BaseException, timeout_s: float) -> str:
    """The cause a request that got no terminal reports: a bare timeout says it timed out and after how long.

    A bare ``TimeoutError`` has an empty message, so the class name alone read like a transport fault. A timeout with
    its own message keeps that message; any other exception keeps its message or its class name.
    """
    message = str(exc)
    if message:
        return message
    if isinstance(exc, (TimeoutError, InfraTimeoutError)):
        return f"timed out after {timeout_s:g} s waiting for a terminal ({type(exc).__name__})"
    return type(exc).__name__


def load_node_topics(package: str) -> ModelScmTopics:
    """The tenant node's dispatch topics, read from its contract like the ticket CLI reads its own."""
    contract = yaml.safe_load(
        resources.files(package).joinpath("contract.yaml").read_text()
    )
    dispatch = contract["runtime_dispatch"]
    return ModelScmTopics(
        command=dispatch["command_topic"], **dispatch["terminal_events"]
    )


def build_responder_probe(
    overlay: ModelScenarioTenantReadOverlay,
    *,
    nodes: Sequence[str],
    workspace_env: str,
    environment: Mapping[str, str],
) -> Callable[[], bool]:
    """A probe that is True when every node in ``nodes`` has a runtime consumer on its command topic.

    The tenant reads and the delegate command are answered by the dev runtime's consumers, which leave their groups while
    the runtime redeploys. Evidence that could not be read counts as present: the probe only holds a run back for a
    consumer the broker reports missing, never for a diagnostic it could not make.
    """
    commands = tuple(
        (package.rsplit(".", 1)[-1], load_node_topics(package).command)
        for package in nodes
    )

    def present() -> bool:
        omnibase_path = environment.get(workspace_env, "").strip()
        bus_opts: dict[str, Any] = {
            "bus": overlay.bus,
            "bus_lane": overlay.bus_lane,
            "kafka_bootstrap": None,
            "omnibase_path": Path(omnibase_path) if omnibase_path else None,
        }

        async def read() -> bool:
            async with _open_bus(bus_opts) as opened:
                for node_name, command_topic in commands:
                    evidence = await diagnose_scm_timeout(
                        opened, node_name, command_topic
                    )
                    if evidence.reason in (
                        "no_consumer_for_topic",
                        "consumer_group_rebalancing",
                    ):
                        return False
            return True

        try:
            return asyncio.run(read())
        except (TimeoutError, LabRunBusError, InfraTimeoutError, InfraConnectionError):
            return True

    return present


def failed_terminal_reason(payload: Mapping[str, Any]) -> str:
    """The cause a failed tenant read terminal carries, whichever shape answered.

    The tenant node answers with ``reason`` and ``detail``; the runtime's boundary failure terminal (a command that
    reached no dispatcher, a handler that raised) answers with ``failure_code`` and ``failure_reason``. A failed
    terminal that carries neither names the keys it did carry, so a cause is never reported as ``None``.
    """
    code = payload.get("reason") or payload.get("failure_code")
    text = payload.get("detail") or payload.get("failure_reason")
    if code and text:
        return f"{code}: {text}"
    if code or text:
        return str(code or text)
    keys = ", ".join(sorted(payload)) or "none"
    return f"failed terminal carries no reason or failure code (payload keys: {keys})"


def build_bus_request(
    overlay: ModelScenarioTenantReadOverlay,
    *,
    savings_node: str,
    delegations_node: str,
    workspace_env: str,
    environment: Mapping[str, str],
    responders_present: Callable[[], bool] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> BusRequest:
    """The callable the lane injects: it opens the bus and publishes one tenant read command.

    A read with no terminal in time is sent again (``READ_RETRIES`` times) once the responders are back, with a new
    correlation id so a late answer to the first command is never taken for the second's.
    """
    if responders_present is None:
        responders_present = build_responder_probe(
            overlay,
            nodes=(savings_node, delegations_node),
            workspace_env=workspace_env,
            environment=environment,
        )
    topics = {
        EnumTenantReadKind.SAVINGS: load_node_topics(savings_node),
        EnumTenantReadKind.DELEGATIONS: load_node_topics(delegations_node),
    }

    def request(
        command: ModelTenantReadCommand, timeout_s: float
    ) -> ModelTenantReadAnswer:
        answer = request_once(command, timeout_s)
        for _ in range(READ_RETRIES):
            if not answer.no_terminal:
                break
            for _poll in range(RESPONDER_POLLS):
                if responders_present():
                    break
                sleep(RESPONDER_POLL_SECONDS)
            answer = request_once(
                command.model_copy(update={"correlation_id": uuid4()}), timeout_s
            )
        return answer

    def request_once(
        command: ModelTenantReadCommand, timeout_s: float
    ) -> ModelTenantReadAnswer:
        omnibase_path = environment.get(workspace_env, "").strip()
        bus_opts: dict[str, Any] = {
            "bus": overlay.bus,
            "bus_lane": overlay.bus_lane,
            "kafka_bootstrap": None,
            "omnibase_path": Path(omnibase_path) if omnibase_path else None,
        }

        async def call() -> ModelScmTerminal:
            async with _open_bus(bus_opts) as opened:
                return await ScmBusCaller(opened).call_topics(
                    topics=topics[command.kind],
                    request=command,
                    correlation_id=command.correlation_id,
                    timeout_s=timeout_s,
                )

        try:
            terminal = asyncio.run(call())
        except (
            TimeoutError,
            LabRunBusError,
            InfraTimeoutError,
            InfraConnectionError,
        ) as exc:
            return ModelTenantReadAnswer(
                completed=False,
                no_terminal=True,
                reason=f"no tenant read terminal: {no_terminal_detail(exc, timeout_s)}",
            )
        payload = terminal.payload
        if terminal.failed:
            return ModelTenantReadAnswer(
                completed=False, reason=failed_terminal_reason(payload)
            )
        body = payload.get("body")
        if not isinstance(body, dict):
            return ModelTenantReadAnswer(
                completed=False, reason="the completed terminal carries no body"
            )
        return ModelTenantReadAnswer(completed=True, body=dict(body))

    return request
