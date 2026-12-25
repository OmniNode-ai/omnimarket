# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Overlay root read ratchet (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The number of
files that still resolve an overlay root is a committed count ceiling (same shape as effect_bypass_ceiling.yaml) that
only falls: a count above the ceiling is refused, a count below it is refused until the ceiling is lowered to it, and a
ceiling above the merge base's copy is refused. There is no list of exception files.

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
    """Judge the count of overlay root readers against the committed ceiling, which only falls."""

    def handle(
        self, request: ModelOverlayRootReadRatchetRequest
    ) -> ModelOverlayRootReadRatchetVerdict:
        over = request.count > request.ceiling
        slack = request.count < request.ceiling
        raised = (
            request.base_ceiling is not None and request.ceiling > request.base_ceiling
        )
        return ModelOverlayRootReadRatchetVerdict(
            ok=not (over or slack or raised),
            count=request.count,
            ceiling=request.ceiling,
            over=over,
            slack=slack,
            raised=raised,
        )
