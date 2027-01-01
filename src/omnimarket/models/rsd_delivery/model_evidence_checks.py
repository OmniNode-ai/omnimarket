# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The required checks as counts and the head-bound verdict, with every failing name."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_evidence_reading import ModelSourceReading


class CheckState(StrEnum):
    """One closed set of the protocol."""

    pending = "pending"
    green = "green"
    red = "red"


class CheckVerdict(StrEnum):
    """One closed set of the protocol."""

    green = "green"
    red = "red"
    pending = "pending"
    none = "none"


class RedCause(StrEnum):
    """One closed set of the protocol."""

    test_result = "test_result"
    draft_guard = "draft_guard"
    stale_draft_run = "stale_draft_run"
    unclassified = "unclassified"


class ModelFailingCheck(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    name: str
    run: str | None
    attempt: int | None
    head: str
    cause: RedCause | None
    cause_source: str | None
    digest_kind: str | None
    red_outcome: str | None
    job: str | None = None
    facts_job: str | None = None
    facts_head: str | None = None


class ModelChecks(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(
        frozen=True, extra="forbid", strict=True, revalidate_instances="always"
    )

    source: ModelSourceReading
    read_whole: bool
    total: int
    passed: int
    failed: int
    pending: int
    projection_verdict: CheckVerdict
    failing: tuple[ModelFailingCheck, ...]
