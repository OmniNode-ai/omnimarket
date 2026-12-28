# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One host's side of the unit sweep (OMN-28581), run on that host by the sweeping host.

``read`` compares each registry unit on this host and prints one JSON line. ``install <unit>``
installs one stale unit through the registry units installer, refused unless the contract lets
that unit be restarted by itself.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    for_host_platform,
    host_platform,
)

from .handlers import host_units


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_host_reconcile_effect.units")
    parser.add_argument("verb", choices=("read", "install"))
    parser.add_argument("unit", nargs="?", default="")
    parser.add_argument("--omni-home", dest="workspace_root", required=True)
    args = parser.parse_args(argv)
    installer = HandlerRegistryUnits().handle
    root, home = Path(args.workspace_root), Path("~").expanduser()
    text = host_units.contract_text()
    if args.verb == "read":
        read = host_units.read_units(
            root, home, text, installer, for_host_platform, host_platform()
        )
        sys.stdout.write(read.model_dump_json() + "\n")
        return 0
    done = host_units.install_unit(root, home, args.unit, text, installer)
    sys.stdout.write(done.model_dump_json() + "\n")
    return done.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
