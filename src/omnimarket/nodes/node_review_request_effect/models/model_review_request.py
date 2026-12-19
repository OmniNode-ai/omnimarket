# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the automatic PR review and approval request."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class EnumPersonNeed(StrEnum):
    """What a person must still give a PR; anything else needs no request."""

    REVIEW_REQUIRED = "review_required"
    APPROVAL_REQUIRED = "approval_required"


class EnumReviewerSource(StrEnum):
    CODEOWNERS = "codeowners"
    STANDING_LIST = "standing_list"


class EnumRequestOutcome(StrEnum):
    SENT = "sent"
    SENT_UNLOGGED = "sent_unlogged"
    DRY_RUN = "dry_run"
    REFUSED = "refused"
    FAILED = "failed"


class EnumRequestRefusal(StrEnum):
    DRAFT_PR = "draft_pr"
    NO_HANDOFF = "no_handoff"
    HELD = "held"
    BAD_HEAD = "bad_head"
    ALREADY_REQUESTED = "already_requested"
    NO_REVIEWER = "no_reviewer"
    SHARED_CONVERSATION = "shared_conversation"
    SLACK_SENDER_UNAVAILABLE = "slack_sender_unavailable"
    LEDGER_UNAVAILABLE = "ledger_unavailable"
    SEND_FAILED = "send_failed"


class ModelStandingReviewer(_Frozen):
    """One person on the standing reviewer list, with the Slack conversation to ask in."""

    login: str = Field(min_length=1)
    name: str = Field(min_length=1)
    slack_conversation_id: str = Field(min_length=1)
    private_to_operator: bool = Field(
        description="True only for a DM or group made of the operator and allowlisted people."
    )
    standing: bool = Field(
        default=True,
        description="True when the person is asked for a PR that CODEOWNERS names nobody on.",
    )


class ModelPrNeedingPerson(_Frozen):
    """One open PR the watcher state says needs a person, with the facts the rule reads."""

    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    number: int = Field(gt=0)
    head: str = Field(description="The full head sha the request is for.")
    title: str = ""
    url: str = Field(min_length=1)
    author_login: str = ""
    need: EnumPersonNeed
    draft: bool = False
    handoff_msg_seen: bool = Field(
        description="The landing controller hand-off MSG for this PR and head is on the ledger."
    )
    held: bool = Field(
        default=False,
        description="The PR holds a claim-registry claim or a hold label.",
    )
    codeowner_logins: list[str] = Field(
        default_factory=list,
        description="Logins CODEOWNERS names for the changed paths.",
    )


class ModelReviewRequestBatch(_Frozen):
    correlation_id: UUID
    lane: str = Field(min_length=1, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
    operator_first_name: str = Field(min_length=1)
    prs: list[ModelPrNeedingPerson]
    reviewers: list[ModelStandingReviewer]
    ledger_rows: list[str] = Field(
        default_factory=list,
        description="Ledger rows already written; a SENT-ON-BEHALF row naming the PR and head blocks a second send.",
    )
    dry_run: bool = Field(
        default=True, description="Sends are off unless this is false."
    )


class ModelReviewRequestRecord(_Frozen):
    pr: str
    head: str
    person: str = ""
    source: EnumReviewerSource | None = None
    outcome: EnumRequestOutcome
    refusal: EnumRequestRefusal | None = None
    detail: str = ""
    text: str = ""
    permalink: str = ""
    ledger_row: str = ""


class ModelReviewRequestResult(_Frozen):
    correlation_id: UUID
    dry_run: bool
    records: list[ModelReviewRequestRecord]
    sent_count: int
    unlogged_count: int
    refused_count: int
