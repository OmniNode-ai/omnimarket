# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane's leader process: ``onex run-node node_remote_lane_start_orchestrator -- <args>`` (OMN-22848).

It stays alive for the lane's life. It places the lane, appends its CLAIM itself, starts the
engine detached in a session of its own on the placed host, supervises it and appends the
TERMINAL (or a STATUS when the lane closed itself). A SIGTERM stops the engine and closes the
lane only once the stop is confirmed. The exit code is diagnostic only; the ledger decides.

    python -m omnimarket.nodes.node_remote_lane_start_orchestrator.runtime_remote_lane_start --overlay <overlay.yaml> \\
        --ledger <ledger.md> --pool-snapshot <pool.json> --lane <lane> --key <key> \\
        --ticket OMN-<n> --model <model> --brief <brief.md> --run-id <run> [--attempt N] [--assignment JSON] \\
        [--engine claude] [--placement lab] [--parent <lane>] [--repo R --owner O --sha S] \\
        [--repair-target <host> --ssh-reach-file <reach.json>]

There is no default ledger and no environment read: a missing ``--ledger`` refuses, and every
setting is a ``remote_lane_start.*`` key of the overlay (a missing key refuses naming it).
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.adapter_host_pool import (
    SnapshotFileLaneHostPool,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_assignment import (
    brief_has_one_place,
    invalid_input_field,
    parse_assignment,
    prepare_options,
    raw_engine_template,
    run_id_is_reserved,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start import (
    HandlerRemoteLaneStart,
    argument_parser,
    build_real,
    command_request,
    parse_options,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start import (
    plugin_tree as plugin_tree,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
    ASSIGNMENT_REFUSED_LINE,
    EnumStartRefusalField,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    ModelRemoteLaneStartSettings,
)

EXIT_USAGE = 64


def _say(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _expanded(value: str) -> str:
    """A path flag with its environment references filled from this host's environment; a name the
    host does not set stays as written, so the file read that follows names it in its refusal."""
    return os.path.expandvars(value)


def parser(*, assigned: bool = False) -> argparse.ArgumentParser:
    return argument_parser(_expanded, assigned=assigned)


def _refuse(args: argparse.Namespace, field: EnumStartRefusalField) -> int:
    _say(f"{ASSIGNMENT_REFUSED_LINE} lane={args.lane or ''} field={field.value}")
    return EXIT_USAGE


def main(argv: list[str] | None = None) -> int:
    words = sys.argv[1:] if argv is None else argv
    try:
        args, assigned = parse_options(words, _expanded)
    except argparse.ArgumentError as exc:
        sys.stderr.write(f"node_remote_lane_start_orchestrator: {exc}\n")
        return EXIT_USAGE

    assignment = None
    brief = ""
    template: tuple[str, ...] = ()
    if assigned:
        parsed = parse_assignment(args)
        if isinstance(parsed, EnumStartRefusalField):
            return _refuse(args, parsed)
        assignment = parsed
        if not args.brief:
            return _refuse(args, EnumStartRefusalField.BRIEF_DIGEST)
        try:
            with Path(args.brief).open("rb") as source:
                brief = source.read().decode("utf-8")
        except (OSError, ValueError):
            return _refuse(args, EnumStartRefusalField.BRIEF_DIGEST)
        if not prepare_options(args):
            return _refuse(args, EnumStartRefusalField.ASSIGNMENT)
    elif run_id_is_reserved(args.run_id):
        return _refuse(args, EnumStartRefusalField.ASSIGNMENT)

    try:
        overlay = yaml.safe_load(Path(args.overlay).read_text(encoding="utf-8")) or {}
        if assignment is not None:
            template = raw_engine_template(overlay)
            if not brief_has_one_place(template):
                return _refuse(
                    args,
                    invalid_input_field(
                        args, assignment, brief, template, set(), datetime.now(UTC)
                    ),
                )
        settings = ModelRemoteLaneStartSettings.from_overlay(overlay)
        request = command_request(
            args,
            assignment,
            brief if assigned else Path(args.brief).read_text(encoding="utf-8"),
            host_ssh_reach=(
                json.loads(Path(args.ssh_reach_file).read_text(encoding="utf-8"))
                if args.ssh_reach_file
                else {}
            ),
        )
    except (OSError, KeyError, ValueError, AttributeError) as exc:
        if assignment is not None:
            if isinstance(exc, ValidationError):
                invalid = {str(e["loc"][0]) for e in exc.errors() if e["loc"]}
                return _refuse(
                    args,
                    invalid_input_field(
                        args, assignment, brief, template, invalid, datetime.now(UTC)
                    ),
                )
            return _refuse(args, EnumStartRefusalField.ASSIGNMENT)
        sys.stderr.write(f"node_remote_lane_start_orchestrator: refused: {exc}\n")
        return EXIT_USAGE
    stop = {"requested": False}
    signal.signal(signal.SIGTERM, lambda *_: stop.__setitem__("requested", True))
    handler: HandlerRemoteLaneStart = build_real(
        settings,
        SnapshotFileLaneHostPool(Path(args.pool_snapshot)),
        stop_requested=lambda: stop["requested"],
        sleep=time.sleep,
        echo=_say,
    )
    result = handler.handle(request)
    if result.refused_field is not None:
        return result.exit_code
    _say(
        f"REMOTE-LANE-RESULT lane={request.lane} outcome={result.outcome.value} exit={result.exit_code}"
    )
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
