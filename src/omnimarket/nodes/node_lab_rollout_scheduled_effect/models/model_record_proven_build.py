# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request to record a running build as proven, and its answer (OMN-28156)."""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.nodes.node_lab_rollout_scheduled_effect.models.model_proven_build import (
    ModelProvenBuildHold,
)


class ModelRecordProvenBuildRequest(BaseModel):
    """The build tag the namespace runs after an update applied outside the scheduled roll.

    The ``--record-running`` value is the tag alone, or this whole request as one JSON object so it can name holds:
    ``{"tag": "...", "holds": [{"workload": "name/container", "reason": "...", "until": "...Z"}]}``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tag: str
    holds: tuple[ModelProvenBuildHold, ...] = Field(default=(), max_length=20)

    @model_validator(mode="before")
    @classmethod
    def _read_json_request(cls, data: object) -> object:
        if isinstance(data, dict) and set(data) == {"tag"}:
            text = str(data["tag"]).strip()
            if text.startswith("{"):
                return json.loads(text)
        return data

    @field_validator("holds")
    @classmethod
    def _one_hold_per_workload(
        cls, holds: tuple[ModelProvenBuildHold, ...]
    ) -> tuple[ModelProvenBuildHold, ...]:
        if len({hold.workload for hold in holds}) != len(holds):
            raise ValueError("a workload is held twice")
        return holds


class ModelRecordProvenBuildResult(BaseModel):
    """Whether the tag was recorded, and why not when it was not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    tag: str
    recorded: bool
    detail: str = Field(min_length=1)


__all__: list[str] = ["ModelRecordProvenBuildRequest", "ModelRecordProvenBuildResult"]
