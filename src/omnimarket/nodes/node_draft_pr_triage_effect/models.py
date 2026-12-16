"""Typed input and output of the draft PR triage (OMN-25668).

Frozen pydantic models: the runtime's local-invocation check requires typed models.
"""

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

STALE_AFTER_HOURS = 72.0


class ProtocolDraftWriter(Protocol):
    """The two PR writes the triage performs; the default is `onex scm pr-close` / `pr-ready`."""

    def close(self, key: str, reason: str) -> None: ...

    def ready(self, key: str) -> None: ...


class ModelDraftPrTriageRequest(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    prs: Mapping[str, Any]  # PR watcher state "prs": key "<repo>#<n>" -> record
    now: datetime
    ledger_last_row: Mapping[
        str, str
    ]  # key -> ISO stamp of the last ledger row on the PR or its ticket
    live_lane_keys: frozenset[str]  # keys a live lane holds
    writer: Any  # a ProtocolDraftWriter
    stale_after_hours: float = STALE_AFTER_HOURS


class ModelDraftPrTriageResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdicts: dict[str, str] = Field(default_factory=dict)  # key -> "stale" | "live"
    reasons: dict[str, str] = Field(default_factory=dict)  # key -> the measured reason
