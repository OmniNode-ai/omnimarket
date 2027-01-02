# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tick of the Temporal health alarm: read the facts, run the handler, print one JSON result line.

Run by its registry_module_tick unit (``node_host_installer_registry_units``), every 60 s. ``--probe`` validates the
contract settings and returns without a read, a row or a write. Rows are appended over the bus by the append command
the unit's environment names, the ledger writer every host uses; this module never names the ledger file.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import sys
from collections.abc import Mapping
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import yaml

from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.nodes.node_temporal_health_alarm_effect.handlers.handler_temporal_health_alarm import (
    Appender,
    HandlerTemporalHealthAlarm,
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
    "ONEX_TEMPORAL_ORCHESTRATOR_LANE": "orchestrator_lane",
}
# The owner cell that names a role and not a lane: no inbox answers to it, so its MSG goes to the declared lane.
ORCHESTRATOR_ROLE = "orchestrator"


def load_settings(environ: Mapping[str, str]) -> ModelTemporalHealthSettings:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    config = dict(document.get("config") or {})
    for name, key in ENV_OVERRIDES.items():
        if environ.get(name):
            config[key] = environ[name]
    return ModelTemporalHealthSettings.model_validate(config)


def owner_message(row: str, sender: str, orchestrator_lane: str) -> str:
    """The MSG that puts an alarm row in its owner's inbox, or "" for a row that asks for no act (a recovery row).

    Every cell of the MSG comes from the row, so a row sent again is the same two rows.
    """
    alarm = grammar.parse_row(row)
    if alarm is None or alarm.value("state") != "alarm":
        return ""
    owner = alarm.value("owner") or ORCHESTRATOR_ROLE
    to = orchestrator_lane or owner if owner == ORCHESTRATOR_ROLE else owner
    subject = " ".join(
        f"{key}={value}"
        for key in ("alarm", "host", "schedule", "module", "reasons")
        if (value := alarm.value(key))
    )
    # An id is the row's stamp and its sender, and the ledger declares it once, so two alarms of one tick need two
    # senders: the schedule or worker an alarm is about is part of its sender's name.
    about = alarm.value("schedule") or alarm.value("module")
    sender = f"{sender}-{about}" if about else sender
    cells = [
        f"{alarm.stamp} | MSG",
        f"from={sender}",
        f"to={to}",
        f"id={alarm.stamp}-{sender}",
        f"ticket={alarm.value('ticket')}" if alarm.value("ticket") else "",
        f"Temporal alarm needs an act: {subject}. {alarm.value('owner_line') or ''}".strip(),
    ]
    return " | ".join(cell for cell in cells if cell)


def ledger_appender(
    environ: Mapping[str, str],
    lane: str = "temporal-health-alarm",
    *,
    orchestrator_lane: str = "",
) -> Appender:
    """Append each row through the bus append command the unit's environment names; the file is never named.

    The command and the host name are the unit's ``ONEX_LEDGER_BUS_APPEND_COMMAND`` and ``ONEX_LEDGER_HOST_NAME``. The
    request id is derived from the row, so a row retried on the next tick is one request the ledger host answers once.
    A row that asks for an act carries its owner's MSG (:func:`owner_message`) in the same request.
    """
    command = environ.get(BUS_APPEND_COMMAND_ENV, "").strip()
    host = environ.get(HOST_NAME_ENV, "").strip()

    def append(row: str) -> str:
        if not command or not host:
            return f"{BUS_APPEND_COMMAND_ENV} or {HOST_NAME_ENV} is not set"
        message = owner_message(row, lane, orchestrator_lane)
        outcome = CommandLedgerAppender(
            shlex.split(command), lane, host, APPEND_TIMEOUT_SECONDS
        ).append(
            f"{row}\n{message}" if message else row,
            str(uuid5(NAMESPACE_URL, f"onex:temporal-health-alarm:{row}")),
        )
        if outcome.status in ("accepted", "duplicate"):
            return ""
        return f"ledger bus append {outcome.status}: {outcome.message}"

    return append


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_temporal_health_alarm_effect")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--state-dir", default="")
    # The registry_module_tick unit passes --omni-home with --state-dir; the tick reads the registry root from it.
    parser.add_argument("--omni-home", default="")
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
        append=ledger_appender(environ, orchestrator_lane=settings.orchestrator_lane),
    )
    result = handler.handle(
        ModelTemporalHealthAlarmRequest(
            facts=read_facts(settings), host=host, state_dir=state_dir
        )
    )
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0
