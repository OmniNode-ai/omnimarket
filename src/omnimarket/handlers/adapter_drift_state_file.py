# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the open items of the host drift checker's state file (OMN-24239)."""

from __future__ import annotations

import json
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

    def __init__(self, path: Path) -> None:
        self._path = path

    def read(self) -> ModelDriftState:
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            host = str(document["host"])
            items = tuple(
                ModelDriftOpenItem(host=host, **{k: row[k] for k in _ITEM_FIELDS})
                for row in document["open"]
            )
        except (OSError, ValueError, KeyError, TypeError, ValidationError) as exc:
            raise DriftStateUnreadableError(
                f"{self._path}: {type(exc).__name__}"
            ) from exc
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
