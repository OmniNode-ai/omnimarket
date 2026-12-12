# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ratchet's one command (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The files that
still resolve an overlay root are listed in a committed baseline that only shrinks: a file that reads a root and is not
in the baseline is refused, a baseline path that no longer reads a root is refused until it is removed, and a baseline
that carries a path the merge base's baseline did not is refused.

``HandlerOverlayRootReadRatchet.handle(request) -> verdict`` is pure; ``find_overlay_root_readers`` and ``main`` do the
reading. The names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_overlay_root_read_ratchet_compute.adapters.readers import (
    find_overlay_root_readers,
    read_baseline,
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
    parser.add_argument("command", choices=("check", "write-baseline"))
    parser.add_argument("--root", type=Path, default=Path())
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--base-baseline", type=Path, default=None)
    args = parser.parse_args(argv)
    readers = find_overlay_root_readers(args.root)
    if args.command == "write-baseline":
        args.baseline.write_text("".join(f"{p}\n" for p in readers), encoding="utf-8")
        _say(f"wrote {len(readers)} reader path(s) to {args.baseline}")
        return 0
    verdict = HandlerOverlayRootReadRatchet().handle(
        ModelOverlayRootReadRatchetRequest(
            readers=readers,
            baseline=read_baseline(args.baseline),
            base_baseline=(
                read_baseline(args.base_baseline) if args.base_baseline else None
            ),
        )
    )
    for path in verdict.added:
        _say(f"{path}: reads an overlay root and is not in the baseline")
    for path in verdict.stale:
        _say(f"{path}: no longer reads an overlay root; remove it from the baseline")
    for path in verdict.grown:
        _say(
            f"{path}: baseline entry added against the merge base (entries only leave)"
        )
    if not verdict.ok:
        _say(
            "Public nodes read settings through the injected settings store, with defaults in their own contract; "
            "there is no allowlist entry for a new file."
        )
        return 1
    _say(f"overlay-root-read-ratchet: {len(readers)} reader(s), 0 added, 0 stale")
    return 0
