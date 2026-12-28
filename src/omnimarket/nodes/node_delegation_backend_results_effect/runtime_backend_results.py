# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_delegation_backend_results_effect run``: the delegation results of each backend (OMN-27910).

Prints the table (or, with ``--json``, the typed result) and exits 0 when the projection was read, 1 when it was not, 2 when
the settings cannot be found. The settings are the settings store's record of this node; ``--settings-file`` names a YAML
document of the same shape instead, for a read from a machine whose store does not hold it.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import yaml

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.second_arm_scheduled_tick import run_command
from omnimarket.nodes.node_delegation_backend_results_effect.handlers.reader_backend_results import (
    CommandRunner,
    DelegationBackendResultsReader,
)
from omnimarket.nodes.node_delegation_backend_results_effect.models import (
    ModelBackendResultsRequest,
    ModelBackendResultsSettings,
)

OVERLAY_ID = "node_delegation_backend_results_effect"


def load_settings(
    environ: Mapping[str, str], settings_file: str | None
) -> ModelBackendResultsSettings:
    """The settings document: the named file, else the settings store's record of this node."""
    explicit: object | None = None
    if settings_file:
        explicit = yaml.safe_load(Path(settings_file).read_text(encoding="utf-8"))
    return load_store_setting(
        OVERLAY_ID, ModelBackendResultsSettings, environ, explicit=explicit
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: CommandRunner = run_command,
) -> int:
    parser = argparse.ArgumentParser(prog=OVERLAY_ID)
    verbs = parser.add_subparsers(dest="verb", required=True)
    run = verbs.add_parser(
        "run", help="read the projection once and print one row per backend"
    )
    run.add_argument(
        "--hours", type=int, default=24, help="the trailing window in hours"
    )
    run.add_argument(
        "--data-source",
        action="append",
        dest="data_sources",
        help="a projection data source to count (repeatable); default real",
    )
    run.add_argument(
        "--settings-file", help="a YAML settings document instead of the settings store"
    )
    run.add_argument(
        "--json", action="store_true", help="print the typed result as one JSON line"
    )
    args = parser.parse_args(argv)
    env = process_environment() if environ is None else environ
    try:
        settings = load_settings(env, args.settings_file)
        request = ModelBackendResultsRequest(
            window_hours=args.hours,
            **({"data_sources": tuple(args.data_sources)} if args.data_sources else {}),
        )
    except (NodeOverlayError, OSError, ValueError) as exc:
        sys.stderr.write(f"{OVERLAY_ID}: {exc}\n")
        return 2
    result = DelegationBackendResultsReader(settings, runner, env).read(request)
    if args.json:
        sys.stdout.write(result.model_dump_json() + "\n")
    elif result.ok:
        sys.stdout.write(result.table + "\n")
    else:
        sys.stderr.write(
            f"{OVERLAY_ID}: the projection was not read: {result.reason}\n"
        )
    return 0 if result.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
