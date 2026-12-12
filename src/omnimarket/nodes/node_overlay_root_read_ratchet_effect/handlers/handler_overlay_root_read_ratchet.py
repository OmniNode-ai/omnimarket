# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Overlay root read ratchet (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The files that
still resolve an overlay root are listed in a committed baseline that only shrinks: a file that reads a root and is not
in the baseline is refused, a baseline path that no longer reads a root is refused until it is removed, and a baseline
that carries a path the merge base's baseline did not is refused.

``HandlerOverlayRootReadRatchet.handle(request) -> verdict`` is a pure judgement; ``find_overlay_root_readers`` does the
reading, and the node runtime beside the contract is the command line entry. The names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

import re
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
