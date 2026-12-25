# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the lab alarm's dev-image-stale condition (OMN-27647)."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumOnexDevImageStaleOutcome(StrEnum):
    """OK: the running image is the newest tag and no merge waits unbuilt. ALARM: a breach reached its streak bound. INDETERMINATE: a source is unreadable or empty."""

    OK = "OK"
    ALARM = "ALARM"
    INDETERMINATE = "INDETERMINATE"


class ModelRunningWorkload(BaseModel):
    """One runtime workload of the dev namespace: its image tag, the image digest its pods run and its declared replicas."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    tag: str = Field(min_length=1)
    image_id: str
    replicas: int = Field(ge=0)


class ModelDevImageReadings(BaseModel):
    """The three reads of one run: the running workloads, the registry's tags and the newest runtime dev merge time."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workloads: tuple[ModelRunningWorkload, ...]
    registry_tags: tuple[str, ...]
    newest_merge_at: datetime


class ModelOnexDevImageStaleCommand(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str = Field(min_length=1)
    #: False reads without keeping a streak or delivering the verdict, so a probe changes nothing.
    write: bool = True


class ModelOnexDevImageStaleResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    outcome: EnumOnexDevImageStaleOutcome
    readings: tuple[str, ...]
    alarms: tuple[str, ...]
    #: Why the run is INDETERMINATE, or which subjects are still waiting on their streak.
    reasons: tuple[str, ...]
    evidence: str
    failure: str = ""
    delivery: tuple[str, ...] = ()


__all__ = [
    "EnumOnexDevImageStaleOutcome",
    "ModelDevImageReadings",
    "ModelOnexDevImageStaleCommand",
    "ModelOnexDevImageStaleResult",
    "ModelRunningWorkload",
]
