# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A failed cloud call and the line that says it (OMN-27629 AC7)."""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict

from omnimarket.cloud.model_cloud_delegation import (
    ModelCloudDelegationAck,
    ModelCloudDelegationStatus,
)

__all__ = ["ModelCloudCallFailure", "ModelCloudCallFailureRequest"]


class ModelCloudCallFailureRequest(BaseModel):
    """What is known when a cloud call fails.

    ``error`` is a ``ModelOnexError``, pydantic's ``ValidationError`` when the answer was
    JSON but not the gateway's, or what an address that cannot be read raised.
    ``typed`` is the command's options as the person gave them; a command that is
    shown repeats them. ``sends_a_task`` is false for a command that only asks
    (login, receipt). ``accepted`` is the gateway's answer to the task, once it came.
    ``ended`` is the answer in which the gateway said that a task finished or failed. It
    counts only when it names the task of ``accepted``.
    ``no_key`` is there when the saved key could not be read and nothing was called: the
    way to save one by hand, for a computer with no environment to name.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    error: Exception
    gateway: str
    typed: Mapping[str, object]
    sends_a_task: bool = False
    accepted: ModelCloudDelegationAck | None = None
    ended: ModelCloudDelegationStatus | None = None
    no_key: str | None = None


class ModelCloudCallFailure(BaseModel):
    """The one line to show."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line: str
