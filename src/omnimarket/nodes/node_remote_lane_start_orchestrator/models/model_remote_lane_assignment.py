# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The records of a start that belongs to an assignment (fields only)."""

from __future__ import annotations

from enum import StrEnum, auto

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.models.placer_assignment.model_placer_assignment import RunIdentity

#: The reserved beginning of the run id of an assigned start.
ASSIGNED_RUN_ID_PREFIX = "asn-"

#: Every refusal of an assigned start prints one line, at both entry points, holding these words and then
#: ``lane=<lane> field=<field>`` (the field is a value of EnumStartRefusalField), on stdout or stderr. It is the
#: line of an end where nothing was claimed; the result names the same field in ``refused_field``.
ASSIGNMENT_REFUSED_LINE = "REMOTE-LANE-ASSIGNMENT-REFUSED"
#: The words of the refusal when the ledger's row under the request id is not this assignment's CLAIM.
CLAIM_CONFLICT_PHRASE = "claimed by another assignment or not readable"
#: The words an observe answer of an assigned start carries, since it reads no ledger.
OBSERVE_LEDGER_UNREAD_PHRASE = "the ledger was not read"


class EnumStartRefusalField(StrEnum):
    """One closed set of the protocol."""

    ASSIGNMENT = auto()
    REPOSITORY = auto()
    COMMIT = auto()
    BRIEF_DIGEST = auto()
    TICKET = auto()
    ARM = auto()
    CRITERIA = auto()
    HOST = auto()
    ATTEMPT = auto()
    LEASE_ENDS_AT = auto()


class EnumClaimReading(StrEnum):
    """One closed set of the protocol."""

    ALREADY = "already"
    CONFLICT = "conflict"
    ABSENT = "absent"


class EnumCloseReading(StrEnum):
    """What the ledger shows of a claim's closing row; the value is the words the answer prints."""

    SETTLED = "claimed and settled"
    NOT_SETTLED = "claimed, not settled"
    NOT_DECIDABLE = "claimed, not decidable"


class ModelRealStartFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str | None = None
    commit: str | None = None
    brief_digest: str | None = None
    ticket: str | None = None
    arm: str | None = None
    criteria: tuple[str, ...] | None = None
    attempt: int | None = None


class ModelBriefDeclaration(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    arm: str | None = None
    criteria: tuple[str, ...] | None = None


class ModelStartAssignment(BaseModel):
    """The assignment a start belongs to: its run identity and the end of the queue line's lease as the placer read it.

    ``lease_ends_at`` may be left out so that the refusal can name it; this node never sets or lengthens it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    run: RunIdentity
    lease_ends_at: AwareDatetime | None = None


class ModelStartJudgement(BaseModel):
    """One asking of whether a start fits its assignment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run: RunIdentity
    real: ModelRealStartFacts
    host: str | None = None
    now: AwareDatetime
    lease_ends_at: AwareDatetime | None = None


class ModelStartVerdict(BaseModel):
    """The one field a refusal names, or None when the start fits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    refused_field: EnumStartRefusalField | None = None
