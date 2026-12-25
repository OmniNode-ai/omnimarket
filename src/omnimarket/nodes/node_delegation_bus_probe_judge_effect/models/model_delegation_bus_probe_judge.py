# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed payloads of the delegation bus probe judge."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelDelegationBusProbeTerminal(BaseModel):
    """One delegation-completed or delegation-failed delivery, as the runtime hands it over.

    The runtime delivers one flat dict: the wire fields beside the keys it injects (_topic, _event_type, ...). A dict
    with no payload key is read that way. observed_at is when the delivery was read; the runtime injects it as _observed_at.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    topic: str = ""
    event_type: str = ""
    payload: dict[str, Any] = Field(default_factory=dict)
    observed_at: datetime | None = None

    @model_validator(mode="before")
    @classmethod
    def _lift_injected_delivery(cls, data: Any) -> Any:
        if not isinstance(data, dict) or "payload" in data:
            return data
        return {
            "topic": str(data.get("_topic") or data.get("topic") or ""),
            "event_type": str(data.get("_event_type") or ""),
            "observed_at": data.get("_observed_at"),
            "payload": {k: v for k, v in data.items() if not str(k).startswith("_")},
        }


class ModelBoardProbeResult(BaseModel):
    """The board-probe-result.v1 wire payload (the shape the board probe results projection folds)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_id: str
    subject_kind: str
    subject: str
    repo: str
    sha: str
    surface_instance: str
    execution_id: str
    outcome: Literal["PASS", "FAIL", "INDETERMINATE"]
    reasons: list[str]
    evidence_items: list[str]
    finished_at: datetime


__all__: list[str] = ["ModelBoardProbeResult", "ModelDelegationBusProbeTerminal"]
