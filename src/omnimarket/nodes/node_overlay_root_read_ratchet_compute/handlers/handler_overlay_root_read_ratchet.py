# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of the overlay root read ratchet (OMN-27463): no new source file reads an overlay root or its resolver.

Public nodes read settings through the injected settings store, with defaults in their own contracts. The files that
still resolve an overlay root are listed in a committed baseline that only shrinks: a file that reads a root and is not
in the baseline is refused, a baseline path that no longer reads a root is refused until it is removed, and a baseline
that carries a path the merge base's baseline did not is refused.

``HandlerOverlayRootReadRatchet.handle(request) -> verdict`` is pure; ``find_overlay_root_readers`` and ``main`` do the
reading. The names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

from omnimarket.nodes.node_overlay_root_read_ratchet_compute.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
    ModelOverlayRootReadRatchetVerdict,
)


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
