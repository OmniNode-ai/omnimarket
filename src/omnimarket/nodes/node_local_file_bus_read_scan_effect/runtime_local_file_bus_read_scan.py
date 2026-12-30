# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line entry of the local-file bus-read scan node (OMN-26316).

``python -m omnimarket.nodes.node_local_file_bus_read_scan_effect.runtime_local_file_bus_read_scan check --root . --baseline FILE [--base-baseline FILE]``
judges the entries found under ``src/`` against the list; ``write-baseline`` rewrites the list from the tree, and is
how a burned-down entry leaves it. Exit 0 when the ratchet holds, 1 when it does not.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.models.model_local_file_bus_read_scan import (
    ModelLocalFileBusReadScanRequest,
)
from omnimarket.nodes.node_local_file_bus_read_scan_effect.handlers.handler_local_file_bus_read_scan import (
    HandlerLocalFileBusReadScan,
    find_local_file_readers,
    read_entries,
)

_HEAD = (
    "# Shrink-only list of source files that read or write a local file where a bus read exists (OMN-26316,\n"
    "# RULING 2026-12-09T22:06:48Z). Format: <category> <path>. A file not listed is refused; a listed file that no longer\n"
    "# reads one must be removed (write-baseline); the list may not grow past the merge base's copy.\n"
)


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="local-file-bus-read-scan")
    parser.add_argument("command", choices=("check", "write-baseline"))
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--base-baseline", type=Path, default=None)
    args = parser.parse_args(argv)
    found = find_local_file_readers(args.root)
    if args.command == "write-baseline":
        args.baseline.write_text(
            _HEAD + "".join(f"{e}\n" for e in found), encoding="utf-8"
        )
        _say(f"wrote {len(found)} entries to {args.baseline}")
        return 0
    verdict = HandlerLocalFileBusReadScan().handle(
        ModelLocalFileBusReadScanRequest(
            found=found,
            baseline=read_entries(args.baseline),
            base_baseline=(
                read_entries(args.base_baseline) if args.base_baseline else None
            ),
        )
    )
    for entry in verdict.added:
        _say(f"new local-file reader (read it from the bus): {entry}")
    for entry in verdict.stale:
        _say(f"no longer a reader, remove it from the list (write-baseline): {entry}")
    for entry in verdict.raised:
        _say(f"listed beyond the merge base's list (the list only shrinks): {entry}")
    if not verdict.ok:
        _say(
            "Work moves onto the bus (RULING 2026-12-09T22:06:48Z); there is no allowlist entry for a new file."
        )
        return 1
    _say(f"local-file-bus-read-scan: {verdict.count} entr(ies), list holds")
    return 0


if __name__ == "__main__":
    sys.exit(main())
