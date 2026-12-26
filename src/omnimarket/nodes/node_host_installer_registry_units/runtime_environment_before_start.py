# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bring a project to the environment of its present lock before a unit starts its programs (OMN-28506).

``python -m ...runtime_environment_before_start --project P --python PY`` builds ``P/.venvs/<fingerprint>`` when it is
missing, checks it against the programs the registry units start, and switches ``P/.venv`` to it, the same way an
install does. Exit 1 names the cause on stdout and leaves the former environment live.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.handlers.lock_environment import ensure_environment
from omnimarket.nodes.node_host_installer_registry_units.handlers.branch_install_prune import (
    process_texts,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_environment_extras,
    run_command,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_environment_before_start")
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--python", required=True)
    args = parser.parse_args(argv)
    uv = shutil.which("uv")
    if uv is None:
        sys.stdout.write("uv is not on PATH\n")
        return 1
    built = ensure_environment(
        run_command,
        uv,
        args.python,
        args.project,
        programs=HandlerRegistryUnits().unit_programs(args.project),
        processes=lambda: process_texts(run_command, Path("/proc")),
        extras=load_environment_extras(),
    )
    sys.stdout.write(f"{built.cause or built.path or 'no lock'}\n")
    return 1 if built.cause else 0


if __name__ == "__main__":
    raise SystemExit(main())
