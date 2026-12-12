# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Overlay root read ratchet (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The files that
still resolve an overlay root are listed in a committed baseline that only shrinks: a file that reads a root and is not
in the baseline is refused, a baseline path that no longer reads a root is refused until it is removed, and a baseline
that carries a path the merge base's baseline did not is refused.

``HandlerOverlayRootReadRatchet.handle(request) -> verdict`` is a pure judgement; ``find_overlay_root_readers`` and ``main`` do the
reading. The names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from omnimarket.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
    ModelOverlayRootReadRatchetVerdict,
)

_NAMES = (
    "OVERLA" + "YS_CLONE",
    "ONEX_SKILL_OVERLAY" + "_ROOTS",
    "overlay" + "_roots",
    "node_overlay" + "_reader",
    "node_overlay_resolved" + "_roots",
    "overlay" + "_keys",
)
_READS_A_ROOT = re.compile("|".join(_NAMES))
_SCAN_DIR = "src"


def find_overlay_root_readers(root: Path) -> tuple[str, ...]:
    """Sorted repo-relative paths of the python files under ``src/`` that name an overlay root or its resolver."""
    found: list[str] = []
    for path in sorted((root / _SCAN_DIR).rglob("*.py")):
        if _READS_A_ROOT.search(path.read_text(encoding="utf-8", errors="replace")):
            found.append(path.relative_to(root).as_posix())
    return tuple(found)


class HandlerOverlayRootReadRatchet:
    """Judge the readers of an overlay root against the shrink-only baseline."""

    def handle(
        self, request: ModelOverlayRootReadRatchetRequest
    ) -> ModelOverlayRootReadRatchetVerdict:
        readers = set(request.readers)
        baseline = set(request.baseline)
        added = tuple(sorted(readers - baseline))
        stale = tuple(sorted(baseline - readers))
        grown = (
            tuple(sorted(baseline - set(request.base_baseline)))
            if request.base_baseline is not None
            else ()
        )
        return ModelOverlayRootReadRatchetVerdict(
            ok=not (added or stale or grown), added=added, stale=stale, grown=grown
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
