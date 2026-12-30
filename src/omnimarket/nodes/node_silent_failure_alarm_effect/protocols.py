# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The same per-host observation and installer boundary for local and remote drainers."""

from collections.abc import Mapping
from datetime import datetime
from typing import Protocol

from omnimarket.models.silent_failure_alarm import (
    ModelDrainerObservation,
    ModelDrainerRepair,
)


class ProtocolDrainerWatch(Protocol):
    def observe(self) -> ModelDrainerObservation:
        """Return what this host's drainer looks like now."""

    def repair(self) -> ModelDrainerRepair:
        """Repair this host's drainer and return what was done."""


class ProtocolAlarmLedger(Protocol):
    """The work ledger as the alarm uses it: a window of rows read, one row appended, both over the bus."""

    def read_rows(self, window_hours: int) -> str:
        """Return the ledger rows of the last ``window_hours`` hours, one row per line."""

    def read_range(self, since: datetime, until: datetime, kind: str) -> str:
        """Return the ``kind`` rows stamped from ``since`` to ``until`` (inclusive), at any age the store holds."""

    def append(self, row: str) -> tuple[bool, str]:
        """Append one row; return whether it was accepted and the reason it was or was not."""


class ProtocolHookEventsReader(Protocol):
    """Each host's newest hook event, read from the hook-event projection (OMN-27826)."""

    def read(self, since: datetime) -> Mapping[str, datetime]:
        """Return host label -> newest event time since ``since``; raise HookEventsUnreadableError naming the source."""
