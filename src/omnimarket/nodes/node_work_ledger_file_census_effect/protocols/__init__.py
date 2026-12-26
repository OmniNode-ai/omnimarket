# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ports of node_work_ledger_file_census_effect."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from omnimarket.nodes.node_work_ledger_file_census_effect.models.model_reader_run import (
    ModelReaderProcessOutcome,
)


class ProtocolRepositorySource(Protocol):
    """The tracked text files of registered repositories. A failed read raises OSError."""

    def present(self, repository: str) -> bool: ...

    def candidates(self, repository: str, tokens: Sequence[str]) -> tuple[str, ...]:
        """Paths of tracked files that may name any token (a superset is allowed)."""
        ...

    def read(self, repository: str, path: str) -> str | None:
        """The file's text, or None when it is binary or over the size bound."""
        ...


class ProtocolRatchetStore(Protocol):
    """The shrink-only ratchet file. A failed read raises OSError or ValueError."""

    def read(self) -> dict[str, int]: ...


class ProtocolFileBaselineStore(Protocol):
    """The shrink-only per-file baseline, ``{repository: {path: hits}}``. A failed read raises OSError or ValueError."""

    def read(self) -> dict[str, dict[str, int]]: ...


class ProtocolReaderClock(Protocol):
    """The time a reader run judges a row's age against, timezone-aware."""

    def now(self) -> datetime: ...


class ProtocolReaderProcess(Protocol):
    """Start one reader command with each missing-path variable naming a file that does not exist."""

    def run(
        self,
        repository: str,
        argv: Sequence[str],
        missing_path_variables: Sequence[str],
        timeout_seconds: float,
    ) -> ModelReaderProcessOutcome: ...


__all__ = [
    "ProtocolFileBaselineStore",
    "ProtocolRatchetStore",
    "ProtocolReaderClock",
    "ProtocolReaderProcess",
    "ProtocolRepositorySource",
]
