# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line: ``<dry-run|install|status|readback> --host H [--overlay F] [--hosts F]``."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_host_observability_install_effect.handlers.handler_observability_install import (
    OVERLAY_ENV,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.schedule import (
    ReadbackScheduler,
    load_schedule,
)
from omnimarket.nodes.node_host_observability_install_effect.models.model_observability import (
    ModelObservabilityInstallRequest,
)
from omnimarket.nodes.node_host_observability_install_effect.node import (
    NodeHostObservabilityInstallEffect,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver_route import (
    HandlerLabAlarmDeliverRoute,
)


def _schedule(arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="schedule")
    parser.add_argument("verb", choices=("install", "dry-run", "uninstall", "status"))
    parser.add_argument("--host", default="")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--omni-root", default=os.environ.get("OMNI_HOME", ""))
    parser.add_argument("--overlay", default=os.environ.get(OVERLAY_ENV, ""))
    parser.add_argument(
        "--workspace-root",
        default=os.environ.get("ONEX_WORKSPACE_CONFIG_ROOT", ""),
        help="the workspace config root that holds the lane declaration the bus opener reads; unset, the registry root",
    )
    parser.add_argument("--path-env", default=os.environ.get("PATH", ""))
    parser.add_argument(
        "--settings-env-file",
        default="",
        help="a host file declaring what a run reads its settings through; the unit loads it, the installer never reads it",
    )
    args = parser.parse_args(list(arguments))
    scheduler = ReadbackScheduler(schedule=load_schedule(), home=Path.home())
    if args.verb == "uninstall":
        result = scheduler.uninstall()
    elif args.verb == "status":
        result = scheduler.status()
    elif not (args.host and args.omni_root and args.overlay and args.settings_env_file):
        sys.stderr.write(
            "INDETERMINATE: install needs --host, --omni-root, --overlay and --settings-env-file\n"
        )
        return 3
    else:
        result = scheduler.install(
            python=Path(args.python),
            omni_root=Path(args.omni_root),
            observer_host=args.host,
            overlay_file=Path(args.overlay).resolve(),
            overlay_env=OVERLAY_ENV,
            path_env=args.path_env,
            workspace_root=Path(args.workspace_root) if args.workspace_root else None,
            settings_env_file=Path(args.settings_env_file).resolve(),
            dry_run=args.verb == "dry-run",
        )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    return result.exit_code


def main(argv: Sequence[str]) -> int:
    if argv and argv[0] == "schedule":
        return _schedule(argv[1:])
    parser = argparse.ArgumentParser(prog="node_host_observability_install_effect")
    parser.add_argument("mode", choices=("dry-run", "install", "status", "readback"))
    parser.add_argument("--host", required=True)
    parser.add_argument("--overlay", default="")
    parser.add_argument("--hosts", default="")
    parser.add_argument(
        "--publish",
        action="store_true",
        help="a readback also publishes its result on the bus topic the contract declares",
    )
    args = parser.parse_args(list(argv))
    try:
        request = ModelObservabilityInstallRequest(
            host_name=args.host,
            mode=args.mode.replace("-", "_"),
            overlay_file=args.overlay,
            hosts_file=args.hosts,
            publish=args.publish,
        )
        # The stall alarm goes through the lab alarm delivery, built here at the entry point from its own overlay.
        node = NodeHostObservabilityInstallEffect(
            deliver=HandlerLabAlarmDeliverRoute().handle
        )
        result = node.handle(request)
    except (ValidationError, OSError) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return 3
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if result.uncovered_hosts:
        sys.stdout.write(
            f"UNCOVERED lab_hosts rows with no declared target: {', '.join(result.uncovered_hosts)}\n"
        )
    return result.exit_code
