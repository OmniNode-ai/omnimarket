# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick of the Temporal health alarm: read the facts, run the handler, print one JSON result line.

Each new or recovered episode is published as a request to the lab alarm's delivery, on the bus lane the contract names.

Run by its registry_module_tick unit (``node_host_installer_registry_units``), every 60 s. ``--probe`` validates the
contract settings and returns without a read, a row or a write. Rows are appended over the bus by the append command
the unit's environment names, the ledger writer every host uses; this module never names the ledger file.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import shlex
import socket
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.delegated_test_loop.lane_bus import open_lab_run_bus
from omnimarket.handlers.bus_binding.select import positional_opener
from omnimarket.models.lab_alarm_delivery import ModelLabAlarmDeliveryRequest
from omnimarket.nodes.contract_topics import lab_alarm_delivery_requested_topic
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    Appender,
    HandlerTemporalHealthAlarm,
    Notifier,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.temporal_cli_reader import (
    read_facts,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.models.model_temporal_health_alarm import (
    ModelTemporalHealthAlarmRequest,
    ModelTemporalHealthSettings,
)

BUS_APPEND_COMMAND_ENV = "ONEX_LEDGER_BUS_APPEND_COMMAND"
HOST_NAME_ENV = "ONEX_LEDGER_HOST_NAME"
APPEND_TIMEOUT_SECONDS = 120
CONTRACT = Path(__file__).with_name("contract.yaml")
# Environment overrides of the contract's config, for the installed unit's environment file.
ENV_OVERRIDES = {
    "ONEX_TEMPORAL_CLI": "temporal_cli",
    "ONEX_TEMPORAL_ADDRESS": "address",
    "ONEX_TEMPORAL_NAMESPACE": "namespace",
    "ONEX_TEMPORAL_TASK_QUEUE": "task_queue",
}
# The same, for the one key that is an argv: split as a shell would, run without one.
ENVIRONMENT_IMPORT_COMMAND_ENV = "ONEX_TEMPORAL_ENVIRONMENT_IMPORT_COMMAND"


def load_settings(environ: Mapping[str, str]) -> ModelTemporalHealthSettings:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    config = dict(document.get("config") or {})
    for name, key in ENV_OVERRIDES.items():
        if environ.get(name):
            config[key] = environ[name]
    if environ.get(ENVIRONMENT_IMPORT_COMMAND_ENV):
        config["environment_import_command"] = shlex.split(
            environ[ENVIRONMENT_IMPORT_COMMAND_ENV]
        )
    return ModelTemporalHealthSettings.model_validate(config)


def ledger_appender(
    environ: Mapping[str, str], lane: str = "temporal-health-alarm"
) -> Appender:
    """Append each row through the bus append command the unit's environment names; the file is never named.

    The command and the host name are the unit's ``ONEX_LEDGER_BUS_APPEND_COMMAND`` and ``ONEX_LEDGER_HOST_NAME``. The
    request id is derived from the row, so a row retried on the next tick is one request the ledger host answers once.
    """
    command = environ.get(BUS_APPEND_COMMAND_ENV, "").strip()
    host = environ.get(HOST_NAME_ENV, "").strip()

    def append(row: str) -> str:
        if not command or not host:
            return f"{BUS_APPEND_COMMAND_ENV} or {HOST_NAME_ENV} is not set"
        outcome = CommandLedgerAppender(
            shlex.split(command), lane, host, APPEND_TIMEOUT_SECONDS
        ).append(row, str(uuid5(NAMESPACE_URL, f"onex:temporal-health-alarm:{row}")))
        if outcome.status in ("accepted", "duplicate"):
            return ""
        return f"ledger bus append {outcome.status}: {outcome.message}"

    return append


def bus_notifier(
    settings: ModelTemporalHealthSettings,
    *,
    registry_root: Path | None,
    opener: Callable[
        ..., contextlib.AbstractAsyncContextManager[ProtocolLabRunBus]
    ] = open_lab_run_bus,
) -> Notifier | None:
    """Publish each delivery request on the contract's bus lane; None when no lane or time bound is declared."""
    lane, timeout_s = settings.notice_bus_lane, settings.notice_timeout_s
    if not lane or timeout_s is None:
        return None
    topic = lab_alarm_delivery_requested_topic()
    open_bus = positional_opener(opener)

    async def send(request: ModelLabAlarmDeliveryRequest) -> None:
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=request.model_dump(mode="json"),
            correlation_id=uuid5(NAMESPACE_URL, request.correlation_id),
            event_type=event_type_for(topic),
        )
        async with open_bus("kafka", lane, None, registry_root) as bus:
            await bus.publish(
                topic,
                request.correlation_id.encode("utf-8"),
                envelope.model_dump_json().encode("utf-8"),
            )

    def notify(request: ModelLabAlarmDeliveryRequest) -> str:
        try:
            asyncio.run(asyncio.wait_for(send(request), timeout_s))
        except Exception as exc:  # a notice informs; the tick never fails on it
            return f"publish {topic}: {type(exc).__name__}: {str(exc)[:160]}"
        return ""

    return notify


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_temporal_health_alarm_effect")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--state-dir", default="")
    # The registry_module_tick unit passes --omni-home with --state-dir; the tick reads the registry root from it.
    parser.add_argument("--omni-home", dest="registry_root", default="")
    parser.add_argument("--host", default="")
    args = parser.parse_args(argv)
    environ = dict(os.environ)
    settings = load_settings(environ)
    if args.probe:
        sys.stdout.write(
            json.dumps({"probe": "ok", "task_queue": settings.task_queue}) + "\n"
        )
        return 0
    state_dir = Path(
        args.state_dir
        or environ.get("ONEX_TEMPORAL_HEALTH_STATE_DIR", "")
        or Path.home() / ".onex_state" / "temporal-health-alarm"
    )
    host = args.host or environ.get("ONEX_HOST_NAME", "") or socket.gethostname()
    handler = HandlerTemporalHealthAlarm(
        settings=settings,
        append=ledger_appender(environ),
        notify=bus_notifier(
            settings,
            registry_root=Path(args.registry_root) if args.registry_root else None,
        ),
    )
    result = handler.handle(
        ModelTemporalHealthAlarmRequest(
            facts=read_facts(settings), host=host, state_dir=state_dir
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0
