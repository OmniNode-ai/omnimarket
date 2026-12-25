# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Facts in and facts out of node_rsd_arm_facts_compute (OMN-28005, the plan's T3 and T4).

The per-arm outcomes report (node_rsd_arm_outcomes_compute) reads two sources it cannot produce: per pull request whether every
required check was green when it merged and how many reds came after the hand-off (T4), and per ticket whether it was reopened
(T3). This node derives both from recorded facts: the PR watcher's merges, its last check read of a head, its read of each base
branch's protection, the ledger's hand-off rows, and a ticket's recorded state changes. The two ``ModelSource*`` output models carry
the same field names as the consumer's ``ModelPrSource`` and ``ModelReopenSource`` and a test pins the key sets, because the
consumer forbids extra fields: a producer that drifts is refused at the consumer, never read as zero.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EnumMergeClass(StrEnum):
    """How a merged pull request's required checks stood at its merge. ``unknown`` is a fact nobody could establish, never green."""

    GREEN = "green"
    RED = "red"
    UNKNOWN = "unknown"


class EnumMergeMechanism(StrEnum):
    """How the merge shows in the recorded facts; a label for the reader, never an input of the class."""

    HAND_MERGE = "hand-merge"
    PROTECTED_PATH = "protected-path"
    UNPROTECTED = "unprotected"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelMergedPr(_Frozen):
    """One merged pull request as the watcher recorded it."""

    repository: str = Field(min_length=1)
    number: int = Field(ge=1)
    title: str
    base: str = Field(min_length=1)
    head_sha: str = Field(min_length=1)
    merged_at: AwareDatetime


class ModelOpenPr(_Frozen):
    """One open pull request: a ticket with one still open is not merged."""

    repository: str = Field(min_length=1)
    number: int = Field(ge=1)
    title: str


class ModelCheckRun(_Frozen):
    """One check run's latest state at a head. ``at`` is the completion time of a completed run and the start time of one that is not."""

    name: str = Field(min_length=1)
    status: str
    conclusion: str
    at: AwareDatetime | None = None


class ModelHeadChecks(_Frozen):
    """The watcher's last read of the check runs of one head. ``read_at`` before the merge cannot show a red that came after it."""

    repository: str = Field(min_length=1)
    number: int = Field(ge=1)
    sha: str = Field(min_length=1)
    read_at: AwareDatetime
    runs: tuple[ModelCheckRun, ...] = ()


class ModelBaseProtection(_Frozen):
    """The watcher's read of a base branch's protection and rulesets. ``readable`` False is a read that failed: it protects nothing."""

    repository: str = Field(min_length=1)
    branch: str = Field(min_length=1)
    protected: bool
    enforce_admins: bool
    contexts: tuple[str, ...] = ()
    rule_contexts: tuple[str, ...] = ()
    readable: bool
    read_at: AwareDatetime


class ModelTicketChange(_Frozen):
    """One recorded state change of a ticket, by state type (``completed``, ``canceled``, ``started``, ``unstarted``, ``backlog``, ``triage``)."""

    ticket: str = Field(min_length=1)
    at: AwareDatetime
    from_type: str
    to_type: str


class ModelTicketHistory(_Frozen):
    """The state changes of the tickets that were read. ``tickets_read`` lists every ticket whose history was read, with or without a change:
    a ticket not listed was not read and the output says nothing of it."""

    read_at: AwareDatetime
    basis: str = Field(min_length=1)
    tickets_read: tuple[str, ...] = ()
    changes: tuple[ModelTicketChange, ...] = ()


class ModelRsdArmFactsRequest(_Frozen):
    """Every source with its read time, the recorded ledger rows and ``now``. The handler reads no clock, file or network."""

    now: AwareDatetime
    watcher_read_at: AwareDatetime
    watcher_basis: str = Field(min_length=1)
    merged: tuple[ModelMergedPr, ...] = ()
    open_prs: tuple[ModelOpenPr, ...] = ()
    checks: tuple[ModelHeadChecks, ...] = ()
    protections: tuple[ModelBaseProtection, ...] = ()
    rows: tuple[str, ...] = ()
    rows_covers_from: AwareDatetime | None = None
    history: ModelTicketHistory | None = None
    sample_size: int = Field(default=20, ge=0)


class ModelPrFactOut(_Frozen):
    """Same fields as the consumer's ``ModelPrFact``."""

    repository: str
    number: int
    tickets: tuple[str, ...]
    merged_at: AwareDatetime | None = None
    required_green_at_merge: bool | None = None
    reds_after_handoff: int | None = Field(default=None, ge=0)


class ModelSourcePrs(_Frozen):
    """Same fields as the consumer's ``ModelPrSource``: ``covers_from`` is the earliest merge the watcher holds."""

    read_at: AwareDatetime
    basis: str = Field(min_length=1)
    covers_from: AwareDatetime | None = None
    pull_requests: tuple[ModelPrFactOut, ...] = ()


class ModelReopenFactOut(_Frozen):
    """Same fields as the consumer's ``ModelReopenFact``."""

    ticket: str
    reopened_at: AwareDatetime | None = None


class ModelSourceReopens(_Frozen):
    """Same fields as the consumer's ``ModelReopenSource``."""

    read_at: AwareDatetime
    basis: str = Field(min_length=1)
    tickets: tuple[ModelReopenFactOut, ...] = ()


class ModelMergeClassification(_Frozen):
    """One merged pull request's class with the evidence beside it."""

    repository: str
    number: int
    tickets: tuple[str, ...]
    merged_at: AwareDatetime
    merge_class: EnumMergeClass
    mechanism: EnumMergeMechanism
    evidence: str
    reds_after_handoff: int | None
    handed_off_at: AwareDatetime | None


class ModelRsdArmFactsResult(_Frozen):
    pull_requests: ModelSourcePrs
    reopens: ModelSourceReopens | None
    classifications: tuple[ModelMergeClassification, ...]
    named_merged: int
    unnamed_merged: int
    green: int
    red: int
    unknown: int
    classified_share: float | None
    lines: tuple[str, ...]
