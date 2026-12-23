# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the landing tick's Hostile Reviewer verdict read (OMN-19998)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLandingHostileVerdictRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    short: str  # the PR's ``repo#n`` key
    job: str | None  # the Hostile Reviewer job id at the PR's head; None reads nothing
    now: str  # UTC time the read is recorded at
    memory: dict[str, dict[str, object]] | None = (
        None  # per-PR ``hostile_verdict`` memory: ``job``, ``verdict``, ``at``
    )


class ModelLandingHostileVerdictResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    verdict: (
        str | None
    )  # ``blocked``, ``degraded_quorum``, or None when no verdict was read
    memory: dict[str, object] | None = (
        None  # the PR's memory after the read; None when nothing was read
    )
    log_read: bool = False  # a job log was read (the tick counts it as a class read)
