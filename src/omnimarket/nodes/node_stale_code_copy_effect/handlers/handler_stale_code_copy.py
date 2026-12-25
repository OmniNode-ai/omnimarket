# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name each stale code copy, or judge one unpack destination. Neither writes anything."""

from __future__ import annotations

import time
from pathlib import Path

from omnimarket.nodes.node_stale_code_copy_effect.handlers.code_copies import (
    clones_beside,
    discover_copies,
    read_code_copies,
)
from omnimarket.nodes.node_stale_code_copy_effect.handlers.unpack_guard import (
    judge_destination,
)
from omnimarket.nodes.node_stale_code_copy_effect.models.model_stale_code_copy import (
    ModelStaleCodeCopyRequest,
    ModelStaleCodeCopyResult,
)


class HandlerStaleCodeCopy:
    def handle(self, request: ModelStaleCodeCopyRequest) -> ModelStaleCodeCopyResult:
        root = Path(request.registry_root)
        extra = tuple(Path(p) for p in request.extra_roots)
        if request.operation == "check":
            copies, lines = read_code_copies(
                root, extra, now=time.time(), limits=request.limits
            )
            return ModelStaleCodeCopyResult(copies=tuple(copies), lines=tuple(lines))
        try:
            protected = [*discover_copies(root, extra), *clones_beside(root)]
            reason = judge_destination(
                Path(request.destination),
                protected,
                root,
                timeout_s=request.limits.git_timeout_seconds,
                max_entries=request.limits.max_scanned_entries,
            )
        except OSError as exc:
            # Clones that cannot be listed cannot be protected: refuse.
            reason = f"cannot list the clones: {exc}"
        return ModelStaleCodeCopyResult(refused=bool(reason), reason=reason)
