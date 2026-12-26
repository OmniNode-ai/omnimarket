# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The query member's requests per sender, one window at a time (OMN-27953).

The counting line names each request's sender, so a count per sender meant rebuilding it from
thousands of lines. The member keeps the count itself and logs it as one line when a window has
passed, then starts the next. The window length and the most senders counted by name are the
contract's ``work_ledger_query.sender_counts``; a sender past that bound is counted as ``other``.

The line is logged by the first request taken after the window has passed, so an idle member logs
it late, and ``since`` and ``until`` say what it covers. A restart starts a new window.
"""

from __future__ import annotations

import json
import logging
import threading
from collections import Counter
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_contract import (
    read_contract,
)

_LOGGER = logging.getLogger("omnimarket.nodes.node_work_ledger_query_effect")


class ModelSenderCountSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    window_seconds: float = Field(gt=0, allow_inf_nan=False)
    max_senders: int = Field(ge=1)


def load_sender_count_settings(contract_path: Path) -> ModelSenderCountSettings:
    """The contract's ``work_ledger_query.sender_counts`` (both positive, both required)."""
    contract = read_contract(contract_path)
    section = (contract.get("work_ledger_query") or {}).get("sender_counts") or {}
    return ModelSenderCountSettings.model_validate(section)


class SenderCounts:
    """Requests per sender in the current window. Safe for requests served at once."""

    def __init__(self, settings: ModelSenderCountSettings) -> None:
        self._window = timedelta(seconds=settings.window_seconds)
        self._max_senders = settings.max_senders
        self._lock = threading.Lock()
        self._since: datetime | None = None
        self._counts: Counter[str] = Counter()

    def record(self, sender: str | None, now: datetime) -> None:
        """Count one request; first log the last window's counts when it has passed."""
        name = sender or "none"
        with self._lock:
            if self._since is None:
                self._since = now
            elif now - self._since >= self._window:
                _LOGGER.info(
                    "ledger-query sender-counts since=%s until=%s total=%d counts=%s",
                    self._since.isoformat(),
                    now.isoformat(),
                    self._counts.total(),
                    json.dumps(dict(self._counts.most_common())),
                )
                self._since = now
                self._counts = Counter()
            named = len(self._counts) - ("other" in self._counts)
            if name not in self._counts and named >= self._max_senders:
                name = "other"
            self._counts[name] += 1


@cache
def member_sender_counts(contract_path: Path) -> SenderCounts:
    """The one count of this process: the runtime builds a handler per route, and both count here."""
    return SenderCounts(load_sender_count_settings(contract_path))
