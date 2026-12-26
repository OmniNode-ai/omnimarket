# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the delegation receipts written under a runs directory, one ``<run_id>/receipt.json`` each.

Local files only: no host access, no broker. A receipt's age is its file's modification time.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_delegation_queue_wait import (
    ModelDelegationReceiptReading,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    DelegationReceiptsUnreadableError,
)

#: Where the writers of a receipt have put the two figures, most specific first.
_FIGURE_BLOCKS: tuple[tuple[str, ...], ...] = (
    ("receipt", "result", "terminal_payload", "payload"),
    ("receipt", "result", "terminal_payload"),
    ("receipt", "result", "handler_result"),
    ("receipt", "result"),
)


def _figure(block: dict[str, object], key: str) -> int | None:
    value = block.get(key)
    return value if type(value) is int else None


def _figures(document: object) -> tuple[int | None, int | None]:
    """Both figures from one block, so a queue wait is never paired with another block's execution time."""
    partial: tuple[int | None, int | None] = (None, None)
    for keys in _FIGURE_BLOCKS:
        block = document
        for key in keys:
            block = block.get(key) if isinstance(block, dict) else None
        if not isinstance(block, dict):
            continue
        found = (
            _figure(block, "queue_wait_ms"),
            _figure(block, "execution_duration_ms"),
        )
        if None not in found:
            return found
        if partial == (None, None):
            partial = found
    return partial


class FileDelegationReceiptSource:
    """The receipts of a runs directory modified at or after a time; the path may name environment variables."""

    def __init__(self, runs_dir: str) -> None:
        self._runs_dir = Path(os.path.expandvars(runs_dir))

    def recent(self, since: float) -> Sequence[ModelDelegationReceiptReading]:
        try:
            names = sorted(os.listdir(self._runs_dir))
        except OSError as exc:
            raise DelegationReceiptsUnreadableError(
                f"runs directory {self._runs_dir}: {type(exc).__name__}"
            ) from exc
        readings: list[ModelDelegationReceiptReading] = []
        for name in names:
            path = self._runs_dir / name / "receipt.json"
            try:
                if path.stat().st_mtime < since:
                    continue
                document = json.loads(path.read_text(encoding="utf-8"))
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, ValueError):
                readings.append(
                    ModelDelegationReceiptReading(
                        run_id=name, path=str(path), unreadable=True
                    )
                )
                continue
            queue_wait, execution = _figures(document)
            readings.append(
                ModelDelegationReceiptReading(
                    run_id=name,
                    path=str(path),
                    queue_wait_ms=queue_wait,
                    execution_duration_ms=execution,
                )
            )
        return readings


class InMemoryDelegationReceiptSource:
    """Serves the readings it holds, or refuses with ``unreadable``."""

    def __init__(
        self,
        readings: Sequence[ModelDelegationReceiptReading] = (),
        unreadable: str | None = None,
    ) -> None:
        self.readings = tuple(readings)
        self.unreadable = unreadable

    def recent(self, since: float) -> Sequence[ModelDelegationReceiptReading]:
        if self.unreadable is not None:
            raise DelegationReceiptsUnreadableError(self.unreadable)
        return self.readings


__all__ = ["FileDelegationReceiptSource", "InMemoryDelegationReceiptSource"]
