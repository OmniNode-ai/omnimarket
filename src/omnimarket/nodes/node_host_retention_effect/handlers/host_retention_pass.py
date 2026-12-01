# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The accumulator one host retention pass fills, shared by the handler and the uv cap pass."""

from __future__ import annotations

import errno as errno_module
from dataclasses import dataclass, field

from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelRetentionError,
    ModelRetentionItem,
    ModelRetentionKept,
)


@dataclass
class _Pass:
    """What one pass has found so far; every list is exact, nothing is capped."""

    items: list[ModelRetentionItem] = field(default_factory=list)
    kept: list[ModelRetentionKept] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    error_details: list[ModelRetentionError] = field(default_factory=list)
    # A free-disk cache found under its min_free_gib (the placement bar) by a real run: a tick that then frees 0 bytes failed.
    under_bar: bool = False
    # An OSError in the uv cache class: its tick failed (other classes keep their exit-3 errors with status ok).
    uv_failed: bool = False
    removed: dict[str, int] = field(default_factory=dict)
    freed: dict[str, int] = field(default_factory=dict)
    archived: dict[str, int] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)

    def keep(self, class_name: str, path: str, reason: str) -> None:
        self.kept.append(
            ModelRetentionKept(class_name=class_name, path=path, reason=reason)
        )

    def propose(self, item: ModelRetentionItem) -> None:
        self.items.append(item)

    def done(self, class_name: str, freed: int) -> None:
        self.removed[class_name] = self.removed.get(class_name, 0) + 1
        self.freed[class_name] = self.freed.get(class_name, 0) + freed

    def archived_one(self, class_name: str) -> None:
        self.archived[class_name] = self.archived.get(class_name, 0) + 1

    def begin(self, class_name: str) -> None:
        if class_name not in self.ran:
            self.ran.append(class_name)

    def os_error(self, class_name: str, path: str, exc: OSError) -> None:
        """Record an OSError with its errno and the path it names (``path`` when the error names none)."""
        self.uv_failed = self.uv_failed or class_name == "uv_cache"
        where = str(exc.filename) if exc.filename else path
        code = exc.errno
        self.errors.append(f"{where}: {type(exc).__name__}")
        self.error_details.append(
            ModelRetentionError(
                class_name=class_name,
                path=where,
                errno=code,
                errno_name=errno_module.errorcode.get(code, "") if code else "",
                error_type=type(exc).__name__,
            )
        )
