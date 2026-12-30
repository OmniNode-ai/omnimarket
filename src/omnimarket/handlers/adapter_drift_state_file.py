# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the open items of the host drift checker's state file (OMN-24239)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import ValidationError

from omnimarket.models.model_drift_open_item import (
    ModelDriftOpenItem,
    ModelDriftState,
)


class DriftStateUnreadableError(Exception):
    """The checker's state file is absent or malformed; the message names the path."""


class FileDriftOpenItems:
    """Reads the checker's ``state.json``: ``{"host": str, "open": [{key, kind, declared, observed, first_seen_at, bound_seconds, verdict}]}``."""

    def __init__(self, path: Path, *, also: Path | None = None) -> None:
        self._path = path
        #: A second file of the same shape, written by another node: the host's failed units (OMN-28112). It may be
        #: absent, and one that cannot be read adds nothing and says so, never blocking the checker's own items.
        self._also = also

    def read(self) -> ModelDriftState:
        state = self._read(self._path)
        if self._also is None or not self._also.exists():
            return state
        try:
            extra = self._read(self._also)
        except DriftStateUnreadableError as exc:
            sys.stderr.write(f"open items NOT READ: {exc}\n")
            return state
        return state.model_copy(update={"items": (*state.items, *extra.items)})

    @staticmethod
    def _read(path: Path) -> ModelDriftState:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            host = str(document["host"])
            items = tuple(
                ModelDriftOpenItem(host=host, **{k: row[k] for k in _ITEM_FIELDS})
                for row in document["open"]
            )
        except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
            raise DriftStateUnreadableError(f"{path}: {type(exc).__name__}") from exc
        return ModelDriftState(host=host, items=items)


_ITEM_FIELDS = (
    "key",
    "kind",
    "declared",
    "observed",
    "first_seen_at",
    "bound_seconds",
    "verdict",
)


__all__ = ["DriftStateUnreadableError", "FileDriftOpenItems"]
