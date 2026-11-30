# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The accumulator one host retention pass fills, shared by the handler and the uv cap pass."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelRetentionItem,
    ModelRetentionKept,
)


def describe_error(exc: BaseException) -> str:
    """The exception type and the head of its message: a bare type name hides whether a walk timed out, lost a file or was denied."""
    text = " ".join(str(exc).split())[:160]
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


@dataclass
class _Pass:
    """What one pass has found so far; every list is exact, nothing is capped."""

    items: list[ModelRetentionItem] = field(default_factory=list)
    kept: list[ModelRetentionKept] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    removed: dict[str, int] = field(default_factory=dict)
    freed: dict[str, int] = field(default_factory=dict)
    archived: dict[str, int] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)
    on_removed: Callable[[str, str, int], None] | None = None
    clock: Callable[[], float] | None = None
    deadline: float | None = None

    def spent(self) -> bool:
        """True once the class budget is used up (never when no budget was set)."""
        return (
            self.deadline is not None
            and self.clock is not None
            and self.clock() >= self.deadline
        )

    def remaining(self, limit: float) -> float:
        """``limit`` seconds, cut to what is left of the class budget."""
        if self.deadline is None or self.clock is None:
            return limit
        return max(0.001, min(limit, self.deadline - self.clock()))

    def keep(self, class_name: str, path: str, reason: str) -> None:
        self.kept.append(
            ModelRetentionKept(class_name=class_name, path=path, reason=reason)
        )

    def propose(self, item: ModelRetentionItem) -> None:
        self.items.append(item)

    def done(self, class_name: str, freed: int, path: str = "") -> None:
        self.removed[class_name] = self.removed.get(class_name, 0) + 1
        self.freed[class_name] = self.freed.get(class_name, 0) + freed
        if path and self.on_removed is not None:
            self.on_removed(class_name, path, freed)

    def archived_one(self, class_name: str) -> None:
        self.archived[class_name] = self.archived.get(class_name, 0) + 1

    def begin(self, class_name: str) -> None:
        if class_name not in self.ran:
            self.ran.append(class_name)
