"""Typed input and output of the draft PR triage (OMN-25668).

Frozen dataclasses, as in node_green_draft_clock_compute: the offline suites import the handler
with only the standard library installed.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

STALE_AFTER_HOURS = 72.0


class ProtocolDraftWriter(Protocol):
    """The two PR writes the triage performs; the default is `onex scm pr-close` / `pr-ready`."""

    def close(self, key: str, reason: str) -> None: ...

    def ready(self, key: str) -> None: ...


@dataclass(frozen=True)
class ModelDraftPrTriageRequest:
    prs: Mapping[str, Any]  # PR watcher state "prs": key "<repo>#<n>" -> record
    now: datetime
    ledger_last_row: Mapping[
        str, str
    ]  # key -> ISO stamp of the last ledger row on the PR or its ticket
    live_lane_keys: frozenset[str]  # keys a live lane holds
    writer: ProtocolDraftWriter
    stale_after_hours: float = STALE_AFTER_HOURS


@dataclass(frozen=True)
class ModelDraftPrTriageResult:
    verdicts: dict[str, str] = field(default_factory=dict)  # key -> "stale" | "live"
    reasons: dict[str, str] = field(default_factory=dict)  # key -> the measured reason
