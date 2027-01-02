# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An open item of the host drift checker's state file, read by more than one node (OMN-24239)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
#: The kind of an open item that is a lab unit's failed run, written by the host's unit-failure command (OMN-28112).
FAILED_UNIT_KIND = "failed-unit"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelDriftOpenItem(_Frozen):
    """One open item of the host drift checker's state file."""

    host: str
    key: str
    kind: str
    declared: str
    observed: str
    first_seen_at: str
    bound_seconds: int
    verdict: str

    @field_validator("first_seen_at")
    @classmethod
    def _first_seen_is_a_real_stamp(cls, value: str) -> str:
        try:
            datetime.strptime(value, _STAMP)
        except ValueError as exc:
            raise ValueError(
                "first_seen_at must be a UTC stamp of the form YYYY-MM-DDTHH:MM:SSZ"
            ) from exc
        return value


class ModelDriftState(_Frozen):
    """The host the checker ran on and its open items."""

    host: str
    items: tuple[ModelDriftOpenItem, ...]


__all__ = ["FAILED_UNIT_KIND", "ModelDriftOpenItem", "ModelDriftState"]
