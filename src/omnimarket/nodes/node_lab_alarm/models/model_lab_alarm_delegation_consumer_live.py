# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's delegation-consumer-live condition (OMN-27589)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumDelegationConsumerLiveOutcome(StrEnum):
    """OK: a live member consumes the topic. ALARM: none does. INDETERMINATE: the broker was not read."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class EnumDelegationConsumerLiveFault(StrEnum):
    """The named break a drill injects; a drill reads nothing and delivers nothing."""

    NONE = "none"
    CONSUMER_ABSENT = "consumer-absent"


class ModelDelegationConsumerLiveSettings(BaseModel):
    """The contract's ``delegation_consumer_live`` block; the code holds no default of its own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1)
    #: The node whose consumer group serves the topic; other readers of the topic do not count.
    consumer_node: str = Field(min_length=1)
    #: Group states in which a member counts as live.
    live_states: tuple[str, ...] = Field(min_length=1)
    read_timeout_seconds: float = Field(gt=0)


class ModelDelegationConsumerGroup(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    group: str
    state: str
    members: int = Field(ge=0)


class ModelDelegationConsumerLiveCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without delivering.
    write: bool = True
    fault: EnumDelegationConsumerLiveFault = EnumDelegationConsumerLiveFault.NONE


class ModelDelegationConsumerLiveResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumDelegationConsumerLiveOutcome
    fault: EnumDelegationConsumerLiveFault
    subject: str
    groups: tuple[ModelDelegationConsumerGroup, ...]
    alarms: tuple[str, ...]
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumDelegationConsumerLiveFault",
    "EnumDelegationConsumerLiveOutcome",
    "ModelDelegationConsumerGroup",
    "ModelDelegationConsumerLiveCommand",
    "ModelDelegationConsumerLiveResult",
    "ModelDelegationConsumerLiveSettings",
]
