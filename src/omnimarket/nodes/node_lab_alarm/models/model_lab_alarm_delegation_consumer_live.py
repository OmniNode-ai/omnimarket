# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's delegation-consumer-live condition (OMN-27589)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumDelegationConsumerLiveOutcome(StrEnum):
    """OK: the serving node has a live member on the topic. ALARM: it has none. INDETERMINATE: the broker was not read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelDelegationConsumerLiveSettings(BaseModel):
    """The contract's ``delegation_consumer_live`` block; neither value has a default in code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1)
    #: The service and node whose consumer group answers the topic.
    serving_service: str = Field(min_length=1)
    serving_node: str = Field(min_length=1)
    timeout_seconds: float = Field(gt=0)


class ModelTopicGroupReading(BaseModel):
    """One consumer group with members: its state, and how many members hold a partition of the topic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    group: str
    state: str
    members: int = Field(ge=0)
    topic_members: int = Field(ge=0)


class ModelTopicConsumers(BaseModel):
    """What the broker listed, and the groups whose members were read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    listed: int = Field(ge=0)
    groups: tuple[ModelTopicGroupReading, ...]


class ModelDelegationConsumerLiveCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelDelegationConsumerLiveResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDelegationConsumerLiveOutcome
    alarms: tuple[str, ...]
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumDelegationConsumerLiveOutcome",
    "ModelDelegationConsumerLiveCommand",
    "ModelDelegationConsumerLiveResult",
    "ModelDelegationConsumerLiveSettings",
    "ModelTopicConsumers",
    "ModelTopicGroupReading",
]
