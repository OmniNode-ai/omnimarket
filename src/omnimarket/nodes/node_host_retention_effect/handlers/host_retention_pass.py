# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The accumulator one host retention pass fills, shared by the handler and the uv cap pass."""

from __future__ import annotations

import errno as errno_module
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelRetentionError,
    ModelRetentionItem,
    ModelRetentionKept,
)


def _held_by_mount(entry: Path, sources: set[str]) -> bool:
    """A running container bind-mounts the entry or something inside it."""
    text = str(entry)
    return any(source == text or source.startswith(text + "/") for source in sources)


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
    # Declared folders that do not exist: reported, never a failure of the pass (OMN-24955).
    absent: list[str] = field(default_factory=list)
    error_details: list[ModelRetentionError] = field(default_factory=list)
    # A free-disk cache found under its min_free_gib (the placement bar) by a real run: a tick that then frees 0 bytes failed.
    under_bar: bool = False
    # An OSError in the uv cache class: its tick failed (other classes keep their exit-3 errors with status ok).
    uv_failed: bool = False
    removed: dict[str, int] = field(default_factory=dict)
    freed: dict[str, int] = field(default_factory=dict)
    archived: dict[str, int] = field(default_factory=dict)
    ran: list[str] = field(default_factory=list)
    on_removed: Callable[[str, str, int], None] | None = None
    clock: Callable[[], float] | None = None
    # Classes whose time budget ended before every candidate was visited, with the candidates left unvisited.
    unvisited: dict[str, int] = field(default_factory=dict)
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

    def entry_spent(self, seconds: float) -> Callable[[], bool]:
        """A check that turns true when ``seconds`` have passed or the class budget is spent; never true with no budget set.

        It reads the clock once per 64 asks, the first read starting the entry's ``seconds``, so a small tree never reads it.
        """
        if self.clock is None or self.deadline is None:
            return lambda: False
        clock, deadline = self.clock, self.deadline
        asked = 0
        limit: list[float] = []

        def spent() -> bool:
            nonlocal asked
            asked += 1
            if asked % 64 != 0:
                return False
            now = clock()
            if not limit:
                limit.append(min(deadline, now + seconds))
            return now >= limit[0]

        return spent

    def keep(self, class_name: str, path: str, reason: str) -> None:
        self.kept.append(
            ModelRetentionKept(class_name=class_name, path=path, reason=reason)
        )

    def budget_spent(self, class_name: str, unvisited: int) -> None:
        self.unvisited[class_name] = unvisited

    def kept_by_reason(self, class_name: str) -> dict[str, int]:
        """The kept entries of one class counted per reason, reasons in name order."""
        counts: dict[str, int] = {}
        for item in self.kept:
            if item.class_name == class_name:
                counts[item.reason] = counts.get(item.reason, 0) + 1
        return dict(sorted(counts.items()))

    def stalled_classes(self) -> list[str]:
        """Classes whose budget ended with nothing removed while entries were kept."""
        return [
            name
            for name in self.unvisited
            if self.removed.get(name, 0) == 0 and self.kept_by_reason(name)
        ]

    def stalled_text(self, class_name: str) -> str:
        counts = ", ".join(
            f"{reason}={count}"
            for reason, count in self.kept_by_reason(class_name).items()
        )
        return (
            f"{class_name}: time budget spent with removed 0; kept {counts}; "
            f"{self.unvisited[class_name]} candidates not visited"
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

    def os_error(self, class_name: str, path: str, exc: OSError) -> None:
        """Record an OSError with its errno and the path it names (``path`` when the error names none)."""
        self.uv_failed = self.uv_failed or class_name == "uv_cache"
        where = str(exc.filename) if exc.filename else path
        code = exc.errno
        # The cause rides with the path: a bare type name hid why `uv cache size` failed on a pool host.
        self.errors.append(f"{where}: {describe_error(exc)}")
        self.error_details.append(
            ModelRetentionError(
                class_name=class_name,
                path=where,
                errno=code,
                errno_name=errno_module.errorcode.get(code, "") if code else "",
                error_type=type(exc).__name__,
            )
        )
