# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line entry of the overlay root read ratchet node (OMN-27463).

``python -m omnimarket.nodes.node_overlay_root_read_ratchet_effect.runtime_overlay_root_read_ratchet check``
``--root . --baseline FILE [--base-baseline FILE]`` judges the count of readers under ``src/`` against the ceiling file;
``write-baseline`` rewrites the ceiling from the tree. Exit 0 when the ratchet holds, 1 when it does not.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from omnimarket.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
)
from omnimarket.nodes.node_overlay_root_read_ratchet_effect.handlers.handler_overlay_root_read_ratchet import (
    HandlerOverlayRootReadRatchet,
    find_overlay_root_readers,
)

_KEY = "overlay_root_readers"


def _read_ceiling(path: Path) -> int:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return int(data["repositories"]["omnimarket"]["counts"][_KEY])


def _write_ceiling(path: Path, count: int) -> None:
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    head = "".join(
        line for line in text.splitlines(keepends=True) if line.startswith("#")
    )
    body = f"schema_version: 1\nticket: OMN-27463\nrepositories:\n  omnimarket:\n    counts:\n      {_KEY}: {count}\n"
    path.write_text(head + body, encoding="utf-8")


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
        _write_ceiling(args.baseline, len(readers))
        _say(f"wrote ceiling {len(readers)} to {args.baseline}")
        return 0
    verdict = HandlerOverlayRootReadRatchet().handle(
        ModelOverlayRootReadRatchetRequest(
            count=len(readers),
            ceiling=_read_ceiling(args.baseline),
            base_ceiling=(
                _read_ceiling(args.base_baseline) if args.base_baseline else None
            ),
        )
    )
    if verdict.over:
        _say(
            f"{verdict.count} source files read an overlay root, above the ceiling {verdict.ceiling}: "
            "a new reader is refused; read the setting through the injected settings store"
        )
    if verdict.slack:
        _say(
            f"{verdict.count} source files read an overlay root, below the ceiling {verdict.ceiling}: lower the ceiling to {verdict.count}"
        )
    if verdict.raised:
        _say(f"the ceiling {verdict.ceiling} is above the merge base's (it only falls)")
    if not verdict.ok:
        _say(
            "Public nodes read settings through the injected settings store, with defaults in their own contract; "
            "there is no allowlist entry for a new file."
        )
        return 1
    _say(
        f"overlay-root-read-ratchet: {verdict.count} reader(s), ceiling {verdict.ceiling}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
