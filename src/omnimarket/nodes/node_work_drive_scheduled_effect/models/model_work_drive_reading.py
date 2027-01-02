# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One change as a source shows it, and why a source cannot be read."""

from __future__ import annotations

from dataclasses import dataclass


class WatcherUnreadError(RuntimeError):
    """The watcher state cannot be read as current."""


@dataclass(frozen=True)
class ChangeReading:
    """One change as a source shows it."""

    state: str | None
    draft: bool | None
    head: str | None
    required_red: bool | None
    red_contexts: tuple[str, ...]
    ticket: str | None
    author: str | None = None


__all__ = ["ChangeReading", "WatcherUnreadError"]
