# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command, the broker reading and the result of node_topic_retention_apply_effect."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EnumRetentionMode(StrEnum):
    PLAN = "plan"
    APPLY = "apply"


class ModelTopicRetentionCommand(BaseModel):
    """One run. The mode defaults to the run that changes nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    mode: EnumRetentionMode = EnumRetentionMode.PLAN


class ModelLiveTopicRetention(BaseModel):
    """One topic as the broker holds it. A negative value is the broker's "no limit"."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    retention_bytes: int
    retention_ms: int
    partitions: int = Field(ge=1)
    replicas: int = Field(ge=1)


class ModelVolumeReading(BaseModel):
    """The broker data volume, with the time it was read (UTC, ISO 8601)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_bytes: int = Field(ge=0)
    free_bytes: int = Field(ge=0)
    read_at: str = Field(min_length=1)


class ModelTopicRetentionDifference(BaseModel):
    """One setting of one topic that is not what the settings store says."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str
    setting: Literal["retention.bytes", "retention.ms"]
    live: int
    wanted: int


class ModelTopicRetentionResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    mode: EnumRetentionMode
    status: Literal["planned", "applied", "refused"]
    refusal_reasons: tuple[str, ...] = ()
    differences: tuple[ModelTopicRetentionDifference, ...] = ()
    #: retention.bytes of every listed topic times its partitions and replicas.
    wanted_total_bytes: int | None = None
    volume: ModelVolumeReading | None = None
    #: The topics the broker was asked to change, in order.
    changed_topics: tuple[str, ...] = ()

    @property
    def failed(self) -> bool:
        return self.status == "refused"
