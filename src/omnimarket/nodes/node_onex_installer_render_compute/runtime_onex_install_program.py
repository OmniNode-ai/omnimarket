# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command line of the program that the installer carries (OMN-26620 AC229, AC237).

The rendered installer writes this module and the ones it uses into its temporary folder and
runs it there: ``load`` has the files of onex's list and puts the new onex together, ``place``
puts it in the place of the installed one. The script hands ``main`` the way to open an
address. Standard library only.
"""

from __future__ import annotations

import argparse
import signal
from collections.abc import Callable, Sequence
from typing import Any

from omnimarket.handlers.onex_install_program import load_command, place_command

STOPPED = 130


def _stop(number: int, _: object) -> None:
    raise KeyboardInterrupt


def main(opener: Callable[..., Any], argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onex installer")
    commands = parser.add_subparsers(required=True)
    loading = commands.add_parser("load")
    for name in (
        *("uv", "pages", "package", "version", "python"),
        *("live", "aside", "home", "kept", "log"),
    ):
        loading.add_argument(f"--{name}", required=True)
    loading.add_argument("--all", action="store_true")
    for name in ("seconds", "over", "after", "finish"):
        loading.add_argument(f"--{name}", type=float, required=True)
    loading.set_defaults(run=load_command, opener=opener)
    placing = commands.add_parser("place")
    for name in ("new", "live", "launchers", "home"):
        placing.add_argument(f"--{name}", required=True)
    placing.add_argument("--seconds", type=float, required=True)
    placing.set_defaults(run=place_command)
    options = parser.parse_args(argv)
    if options.run is load_command:
        # A job that bash starts beside itself ignores ctrl+c: bash ends it with these.
        for number in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(number, _stop)
    try:
        return int(options.run(options))
    except KeyboardInterrupt:
        return STOPPED
