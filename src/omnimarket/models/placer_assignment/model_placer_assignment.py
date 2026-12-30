# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The assignment records shared by the placer queue and the lane start (fields only)."""

from __future__ import annotations

from enum import StrEnum, auto

from pydantic import BaseModel, ConfigDict


class AssignmentField(StrEnum):
    """The fields of an assignment that a refusal names, in the order in which they are compared."""

    REPOSITORY = auto()
    COMMIT = auto()
    BRIEF_DIGEST = auto()
    TICKET = auto()
    ARM = auto()
    CRITERIA = auto()
    HOST = auto()
    ATTEMPT = auto()


class AssignmentFacts(BaseModel):
    """What the assignment says about the job. A part left out is None, and the refusal names it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str | None = None
    commit: str | None = None
    brief_digest: str | None = None
    ticket: str | None = None
    arm: str | None = None
    criteria: tuple[str, ...] | None = None
    host: str | None = None


class RunIdentity(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_key: str
    grant_id: str
    send_number: int
    attempt: int
    revision: int
    lease_number: int
    text_digest: str
    assignment_digest: str
    facts: AssignmentFacts | None = None
