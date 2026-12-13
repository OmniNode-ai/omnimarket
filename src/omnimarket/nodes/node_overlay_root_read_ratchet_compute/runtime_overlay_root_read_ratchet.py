# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ratchet's one command (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The files that
still resolve an overlay root are a committed count ceiling that only falls: more readers than the ceiling are
refused, a ceiling above the count is refused until it is lowered, and a ceiling above the merge base's is refused.

``HandlerOverlayRootReadRatchet.handle(request) -> verdict`` is pure; ``find_overlay_root_readers`` and ``main`` do the
reading. The names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_overlay_root_read_ratchet_compute.adapters.readers import (
    find_overlay_root_readers,
    read_ceiling,
)
from omnimarket.nodes.node_overlay_root_read_ratchet_compute.handlers.handler_overlay_root_read_ratchet import (
    HandlerOverlayRootReadRatchet,
)
from omnimarket.nodes.node_overlay_root_read_ratchet_compute.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
)


def _say(text: str) -> None:
    sys.stdout.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="overlay-root-read-ratchet")
    parser.add_argument("command", choices=("check", "write-ceiling"))
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--ceiling", type=Path, required=True)
    parser.add_argument("--base-ceiling", type=Path, default=None)
    args = parser.parse_args(argv)
    readers = find_overlay_root_readers(args.root)
    if args.command == "write-ceiling":
        args.ceiling.write_text(f"{len(readers)}\n", encoding="utf-8")
        _say(f"wrote ceiling {len(readers)} to {args.ceiling}")
        return 0
    verdict = HandlerOverlayRootReadRatchet().handle(
        ModelOverlayRootReadRatchetRequest(
            readers=readers,
            ceiling=read_ceiling(args.ceiling),
            base_ceiling=(
                read_ceiling(args.base_ceiling) if args.base_ceiling else None
            ),
        )
    )
    if verdict.added:
        _say(
            f"{verdict.added} source file(s) read an overlay root above the ceiling "
            f"({verdict.count} read one now)"
        )
    if verdict.stale:
        _say(
            f"the ceiling is {verdict.stale} above the {verdict.count} readers now; lower it"
        )
    if verdict.grown:
        _say(f"the ceiling is {verdict.grown} above the merge base's (it only falls)")
    if not verdict.ok:
        _say(
            "Public nodes read settings through the injected settings store, with defaults in their own contract; "
            "there is no allowlist entry for a new file."
        )
        return 1
    _say(f"overlay-root-read-ratchet: {verdict.count} reader(s), at the ceiling")
    return 0
