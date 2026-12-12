# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line entry of the overlay root read ratchet node (OMN-27463).

``python -m omnimarket.nodes.node_overlay_root_read_ratchet_effect.runtime_overlay_root_read_ratchet check``
``--root . --baseline FILE [--base-baseline FILE]`` judges the readers under ``src/`` against the baseline;
``write-baseline`` rewrites the baseline from the tree. Exit 0 when the ratchet holds, 1 when it does not.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from omnimarket.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
)
from omnimarket.nodes.node_overlay_root_read_ratchet_effect.handlers.handler_overlay_root_read_ratchet import (
    HandlerOverlayRootReadRatchet,
    find_overlay_root_readers,
)


def _read_baseline(path: Path) -> tuple[str, ...]:
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return tuple(line for line in lines if line and not line.startswith("#"))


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
            baseline=_read_baseline(args.baseline),
            base_baseline=(
                _read_baseline(args.base_baseline) if args.base_baseline else None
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


if __name__ == "__main__":
    sys.exit(main())
