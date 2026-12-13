# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of the overlay root read ratchet (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The number of
files that still resolve an overlay root is a committed count ceiling that only falls: more readers than the ceiling
are refused, a ceiling above the count is refused until it is lowered, and a ceiling above the merge base's is refused.

``HandlerOverlayRootReadRatchet.handle(request) -> verdict`` is pure.
"""

from __future__ import annotations

from omnimarket.nodes.node_overlay_root_read_ratchet_compute.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
    ModelOverlayRootReadRatchetVerdict,
)


class HandlerOverlayRootReadRatchet:
    """Judge the count of overlay root readers against the shrink-only ceiling."""

    def handle(
        self, request: ModelOverlayRootReadRatchetRequest
    ) -> ModelOverlayRootReadRatchetVerdict:
        count = len(set(request.readers))
        added = max(0, count - request.ceiling)
        stale = max(0, request.ceiling - count)
        grown = (
            max(0, request.ceiling - request.base_ceiling)
            if request.base_ceiling is not None
            else 0
        )
        return ModelOverlayRootReadRatchetVerdict(
            ok=not (added or stale or grown),
            count=count,
            added=added,
            stale=stale,
            grown=grown,
        )
