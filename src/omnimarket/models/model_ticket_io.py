# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ticket operation models shared by the ticket core and bus effect."""

from __future__ import annotations

import re
from datetime import date
from enum import StrEnum
from importlib.resources import files
from typing import Literal
from uuid import UUID

import yaml
from omnibase_core.models.ticket.model_ticket_contract import ModelTicketContract
from omnibase_core.models.ticket.model_ticket_draft import ModelTicketDraft
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_guarded_done import (
    EnumGuardedAnswer,
    ModelExpectedTicket,
)
from omnimarket.models.model_requirement_report import ModelRequirementReport

_TICKET_IO_DEFAULTS = yaml.safe_load(
    (files("omnimarket.models") / "contract.yaml").read_text(encoding="utf-8")
)["ticket_io"]

_TICKET_ID_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d+$")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CRITERION_LABEL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,15}$")
CRITERION_LINE_RE = re.compile(
    r"^\s*[-*] \[[ xX]\] (?P<label>[A-Za-z][A-Za-z0-9_-]{0,15}): \S[^\r\n]*\Z"
)


class EnumTicketOperation(StrEnum):
    """What one ``node_create_ticket`` request does (OMN-20595)."""

    CREATE = "create"
    READ = "read"
    READ_BATCH = "read_batch"
    COMMENT = "comment"
    TRANSITION = "transition"
    CLEAR_PROJECT = "clear_project"
    REPAIR_PROJECT = "repair_project"
    LIST_OPEN = "list_open"
    APPEND_CRITERIA = "append_criteria"
    SEARCH = "search"
    REPLACE_CRITERION = "replace_criterion"
    REMOVE_CRITERION = "remove_criterion"
    LIST_COMMENTS = "list_comments"
    READ_FIRST_TEXT = "read_first_text"


def _is_utc_day(value: str) -> bool:
    if not _DAY_RE.match(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


MAX_READ_BATCH = 200
MAX_SEARCH_LIMIT = 100
DEFAULT_SEARCH_LIMIT = 20


def _unset(value: object) -> bool:
    """Left off the wire when unset: a caller built before the field forbids it."""
    return value is None


class ModelTicketBatchEntry(BaseModel):
    """One ticket's answer inside a read_batch result (OMN-27938).

    ``read`` is False when that ticket could not be read; the others are unaffected.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    read: bool
    ticket_status: str = ""
    assignee: str = ""
    assignee_id: str = ""
    title: str = ""
    ticket_url: str = ""
    unread_reason: str = Field(
        default="",
        description="Exception type name, timeout or rate_limited when read is False.",
    )
    chain_read: bool = Field(
        default=False,
        description=(
            "True when parent_id, project_id and project_name were read: an empty "
            "parent_id then means the ticket has no parent. False means they are "
            "unknown, never empty (OMN-28009)."
        ),
    )
    chain_unread_reason: str = Field(
        default="",
        description="Exception type name, timeout or rate_limited when read is True and chain_read is False.",
    )
    parent_id: str = Field(
        default="", description="The parent's identifier, empty when none."
    )
    project_id: str = Field(default="", description="Empty when in no project.")
    project_name: str = Field(default="", description="Empty when in no project.")
    read_at: AwareDatetime | None = Field(
        default=None,
        exclude_if=_unset,
        description="When the ticket was read from Linear; set when max_age_s was above zero.",
    )
    age_s: float | None = Field(
        default=None,
        exclude_if=_unset,
        description="Seconds since read_at; set with read_at.",
    )
    retry_at: AwareDatetime | None = Field(
        default=None,
        exclude_if=_unset,
        description="rate_limited: the UTC time Linear's allowance returns, when Linear named it.",
    )


class ModelTicketFirstText(BaseModel):
    """One ticket's answer to read_first_text: the text at creation, or why there is none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    created_at: str = Field(
        default="", description="As the tracker states it; empty when not read."
    )
    snapshot_at: str | None = Field(
        default=None, description="The revision's own snapshot time, as stated."
    )
    comparison_text: str | None = Field(
        default=None,
        description="The first revision's comparison projection; it is not the markdown.",
    )
    text_form: Literal["rich_text_comparison_text"] = "rich_text_comparison_text"
    reason: Literal[
        "",
        "ticket_unread",
        "history_unread",
        "no_revision_at_creation",
        "revision_unreadable",
        "conflicting_revisions",
    ] = Field(default="", description="Why there is no text; empty when answered.")
    retry_at: AwareDatetime | None = Field(
        default=None,
        exclude_if=_unset,
        description="Unread for a rate limit: the UTC time the tracker named.",
    )


class ModelTicketStateTransition(BaseModel):
    """One move of a ticket from one workflow state to another (OMN-28010)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    from_state: str
    from_type: str = Field(
        description="Linear's state type: triage, backlog, unstarted, started, completed or canceled."
    )
    to_state: str
    to_type: str = Field(description="As from_type.")
    at: AwareDatetime
    actor_id: str = Field(
        default="",
        description="Who made the move; empty when an integration did (OMN-28270).",
    )


class ModelTicketChild(BaseModel):
    """One child of a ticket and the type of its state (OMN-28270)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str = Field(min_length=1)
    state_type: str = Field(description="Linear's state type, as on a transition.")


class ModelTicketSearchEntry(BaseModel):
    """One ticket a search matched (OMN-27958)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket_id: str
    title: str = ""
    ticket_status: str = ""
    assignee: str = ""
    parent_id: str = Field(
        default="", description="The parent's identifier, empty when none."
    )
    ticket_url: str = ""


class ModelTicketCommentEntry(BaseModel):
    """One comment created after a cutoff (OMN-28386). Only its first line is carried."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    comment_id: str
    ticket_id: str = Field(default="", description="Empty for a comment on no ticket.")
    first_line: str = Field(
        default="", description="The body's first line, cut at 300."
    )
    created_at: str


class ModelCreateTicketRequest(BaseModel):
    """Request to create, read or comment on a Linear ticket.

    The contract's ``handler.input_model``: the payload the runtime validates is
    this model, the one ``handle()`` takes (OMN-20595 fixed the drift).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumTicketOperation = Field(
        default=EnumTicketOperation.CREATE,
        description="create (the default), read, read_batch, comment, transition, list_open, append_criteria, replace_criterion, remove_criterion or search.",
    )
    title: str = Field(default="", description="Ticket title (create).")
    description: str = Field(
        default="",
        description="Free-text body or the first-line lane stamp for a draft.",
    )
    draft: ModelTicketDraft | None = None
    draft_id: UUID | None = Field(
        default=None, description="Stable draft identity, reused across deliveries."
    )
    correlation_id: UUID | None = Field(
        default=None, description="Transport correlation for this run."
    )
    ticket_id: str | None = Field(
        default=None, description="Ticket identifier, e.g. OMN-1234 (read, comment)."
    )
    ticket_ids: list[str] = Field(
        default_factory=list,
        description="Ticket identifiers to read in one request (read_batch, read_first_text).",
    )
    readback_attempts: int = Field(
        default=_TICKET_IO_DEFAULTS["readback_attempts"],
        ge=1,
        le=10,
        description="transition to a completed state: reads of the new state and history before the write is unconfirmed (OMN-28270).",
    )
    readback_delay_s: float = Field(
        default=_TICKET_IO_DEFAULTS["readback_delay_s"],
        ge=0,
        le=10,
        description="transition to a completed state: seconds between those reads; Linear's history lags its state.",
    )
    read_timeout_s: float = Field(
        default=30.0,
        gt=0,
        le=120,
        description=(
            "read_batch: seconds one ticket's read may take; past it that ticket is "
            "marked unread and the others are unaffected."
        ),
    )
    max_age_s: float = Field(
        default=0.0,
        ge=0,
        allow_inf_nan=False,
        description=(
            "read and read_batch: above zero, a kept copy no older than this answers with no "
            "Linear request, up to the settings store's ceiling; zero reads live (OMN-27938)."
        ),
    )
    body: str = Field(default="", description="Comment body (comment).")
    state: str = Field(
        default="",
        description=(
            "Workflow state name, e.g. Canceled: the target of a transition, or the "
            "state a search is limited to."
        ),
    )
    query: str = Field(
        default="",
        description="Text a search matches against ticket titles and descriptions (search).",
    )
    assignee: str = Field(
        default="",
        description="Assignee name a search is limited to, matched without regard to case (search).",
    )
    limit: int = Field(
        default=DEFAULT_SEARCH_LIMIT,
        ge=1,
        le=MAX_SEARCH_LIMIT,
        description=f"Most tickets a search returns, 1 to {MAX_SEARCH_LIMIT} (search).",
    )
    since: AwareDatetime | None = Field(
        default=None,
        exclude_if=_unset,
        description="list_comments: only comments created after this instant.",
    )
    repo: str | None = Field(default=None, description="Primary repo for scoping.")
    parent: str | None = Field(default=None, description="Parent ticket ID (OMN-XXXX).")
    blocked_by: list[str] = Field(
        default_factory=list, description="Blocking ticket IDs."
    )
    dry_run: bool = Field(default=False)
    team: str = Field(default="Omninode")
    allow_arch_violation: bool = Field(
        default=False,
        description="Bypass architecture dependency validation (contract input).",
    )
    pillar: str | None = Field(
        default=None,
        description=(
            "Ticket pillar (dashboard, onboarding) that sets the assignee from the shared "
            "pillar owner map; none means the creator."
        ),
    )
    day: str = Field(
        default="",
        description="One UTC day, YYYY-MM-DD, whose lane-created tickets repair_project lists.",
    )
    from_project: str = Field(
        default="",
        description="The project repair_project clears from the tickets it lists (e.g. Ready).",
    )
    project: str = Field(
        default="",
        description=(
            "Refused when non-empty: new tickets go to the Backlog with no project. The "
            "ticket-creation guard refuses it with its project_set finding."
        ),
    )

    criterion_label: str = Field(
        default="",
        description="Criterion label such as AC3 (append_criteria).",
    )
    criterion_line: str = Field(
        default="",
        description=(
            "One criterion line, appended exactly as given, e.g. "
            "'- [ ] AC3: text -- falsifier: text' (append_criteria); or the exact "
            "current text of the line to change (replace_criterion, remove_criterion)."
        ),
    )
    replacement_line: str = Field(
        default="",
        description="The criterion line that takes the named line's place (replace_criterion).",
    )

    judging: bool | None = Field(
        default=None,
        exclude_if=_unset,
        description=(
            "read only: read live, past the kept copies and any read in flight, and "
            "answer the evidence a Done is judged on as ``judged``."
        ),
    )
    expected: ModelExpectedTicket | None = Field(
        default=None,
        exclude_if=_unset,
        description=(
            "transition to the state named Done only: the issue id, state id, assignee "
            "id (null for none) and time of last change the Done was judged on; it is "
            "written only for exactly these."
        ),
    )
    requesting_principal: str = Field(
        default="",
        description=(
            "The principal the write is made for. A write other than a comment to a ticket "
            "assigned to anyone else is refused; empty names no principal."
        ),
    )

    @model_validator(mode="after")
    def _fields_for_operation(self) -> ModelCreateTicketRequest:
        op = self.operation
        if self.judging and op is not EnumTicketOperation.READ:
            raise ValueError("judging is only valid with operation=read")
        if self.expected is not None and (
            op is not EnumTicketOperation.TRANSITION
            or self.state.strip().casefold() != "done"
        ):
            raise ValueError(
                "expected is only valid with operation=transition and state=Done"
            )
        if self.draft is not None:
            if op is not EnumTicketOperation.CREATE or self.draft_id is None:
                raise ValueError("draft requires operation=create and draft_id")
            if not self.draft.title.strip():
                raise ValueError("draft requires a non-blank title")
            if self.title and self.title != self.draft.title:
                raise ValueError("title must match the draft title")
            if self.repo is not None and not self.repo.strip():
                raise ValueError("draft repository must be non-blank")
        elif self.draft_id is not None:
            raise ValueError("draft_id requires a draft")
        edits_line = op in (
            EnumTicketOperation.REPLACE_CRITERION,
            EnumTicketOperation.REMOVE_CRITERION,
        )
        if self.criterion_label and op is not EnumTicketOperation.APPEND_CRITERIA:
            raise ValueError(
                "criterion_label is only valid with operation=append_criteria"
            )
        if self.criterion_line and not (
            edits_line or op is EnumTicketOperation.APPEND_CRITERIA
        ):
            raise ValueError(
                "criterion_line is only valid with operation=append_criteria, "
                "replace_criterion or remove_criterion"
            )
        if self.replacement_line and op is not EnumTicketOperation.REPLACE_CRITERION:
            raise ValueError(
                "replacement_line is only valid with operation=replace_criterion"
            )
        if self.state.strip() and op not in (
            EnumTicketOperation.TRANSITION,
            EnumTicketOperation.SEARCH,
        ):
            raise ValueError("state is only valid with operation=transition or search")
        if (self.query or self.assignee) and op is not EnumTicketOperation.SEARCH:
            raise ValueError("query and assignee are only valid with operation=search")
        if op is EnumTicketOperation.LIST_COMMENTS:
            if self.since is None:
                raise ValueError("operation=list_comments requires since")
            if self.ticket_id:
                raise ValueError("list_comments takes since, not ticket_id")
            return self
        if self.since is not None:
            raise ValueError("since is only valid with operation=list_comments")
        if op is EnumTicketOperation.REPAIR_PROJECT:
            if not _is_utc_day(self.day):
                raise ValueError(
                    f"operation=repair_project requires day as one UTC date YYYY-MM-DD, got {self.day!r}"
                )
            if not self.from_project.strip():
                raise ValueError("operation=repair_project requires from_project")
            return self
        if self.day or self.from_project:
            raise ValueError(
                "day and from_project are only valid with operation=repair_project"
            )
        batched = (
            EnumTicketOperation.READ_BATCH,
            EnumTicketOperation.READ_FIRST_TEXT,
        )
        if self.ticket_ids and op not in batched:
            raise ValueError("ticket_ids is only valid with operation=read_batch")
        if op in batched:
            if not self.ticket_ids or len(self.ticket_ids) > MAX_READ_BATCH:
                raise ValueError(
                    f"operation={op.value} requires 1 to {MAX_READ_BATCH} ticket_ids"
                )
            bad = [t for t in self.ticket_ids if not _TICKET_ID_RE.match(t)]
            if bad:
                raise ValueError(
                    f"operation={op.value} requires ticket_ids like OMN-1234, got {bad[0]!r}"
                )
            if self.ticket_id:
                raise ValueError(f"{op.value} takes ticket_ids, not ticket_id")
            return self
        if op is EnumTicketOperation.SEARCH:
            if not self.query.strip():
                raise ValueError("operation=search requires a non-blank query")
            if self.parent and not _TICKET_ID_RE.match(self.parent):
                raise ValueError(
                    f"operation=search requires parent like OMN-1234, got {self.parent!r}"
                )
            if self.ticket_id:
                raise ValueError("search takes query, not ticket_id")
            return self
        if op is EnumTicketOperation.LIST_OPEN:
            if not self.project.strip():
                raise ValueError("operation=list_open requires project (a project id)")
            return self
        if op is EnumTicketOperation.CREATE:
            if self.draft is None and not self.title.strip():
                raise ValueError("operation=create requires a title")
            return self
        if not self.ticket_id or not _TICKET_ID_RE.match(self.ticket_id):
            raise ValueError(
                f"operation={op.value} requires ticket_id like OMN-1234, "
                f"got {self.ticket_id!r}"
            )
        if op is EnumTicketOperation.COMMENT and not self.body.strip():
            raise ValueError("operation=comment requires a non-empty body")
        if op is EnumTicketOperation.TRANSITION and not self.state.strip():
            raise ValueError("operation=transition requires a non-empty state")
        if op is EnumTicketOperation.APPEND_CRITERIA:
            self._check_criterion()
        if edits_line and not CRITERION_LINE_RE.match(self.criterion_line):
            raise ValueError(
                f"operation={op.value} requires criterion_line as the one criterion "
                "line to change, e.g. '- [ ] AC3: text'"
            )
        if op is EnumTicketOperation.REPLACE_CRITERION and not CRITERION_LINE_RE.match(
            self.replacement_line
        ):
            raise ValueError(
                "operation=replace_criterion requires replacement_line as one "
                "criterion line, e.g. '- [ ] AC3: text'"
            )
        return self

    def _check_criterion(self) -> None:
        label = self.criterion_label
        if not _CRITERION_LABEL_RE.match(label):
            raise ValueError(
                "operation=append_criteria requires criterion_label like AC3, "
                f"got {label!r}"
            )
        line = self.criterion_line
        if (
            "\n" in line
            or "\r" in line
            or not re.match(rf"^- \[[ xX]\] {re.escape(label)}: \S", line)
        ):
            raise ValueError(
                "operation=append_criteria requires criterion_line as one line "
                f"starting '- [ ] {label}: ' followed by the criterion text"
            )


class ModelCreateTicketResult(BaseModel):
    """Result of a ticket create, read or comment request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: str = Field(default="created")
    operation: EnumTicketOperation = Field(default=EnumTicketOperation.CREATE)
    route: Literal["draft", "free_text"] | None = None
    contract: ModelTicketContract | None = None
    fingerprint: str | None = None
    updated_at: str | None = Field(
        default=None, description="Linear's updatedAt from draft write readback."
    )
    ticket_id: str = Field(default="")
    ticket_url: str = Field(default="")
    title: str = Field(default="")
    team: str = Field(default="Omninode")
    ticket_status: str = Field(default="", description="Workflow state name (read).")
    assignee: str = Field(
        default="", description="Assignee name, empty when unassigned (read)."
    )
    assignee_id: str = Field(
        default="",
        description="read: the assignee's tracker id; empty when unassigned or not read.",
    )
    chain_read: bool = Field(
        default=False,
        description="read: True when parent_id and the project fields were read (OMN-28009).",
    )
    parent_id: str = Field(
        default="", description="read: the parent's identifier, empty when none."
    )
    project_id: str = Field(default="", description="read: empty when in no project.")
    project_name: str = Field(default="", description="read: empty when in no project.")
    relations_read: bool = Field(
        default=False,
        description="read: True when every child and attachment was read (OMN-28270).",
    )
    children: list[ModelTicketChild] | None = Field(
        default=None, description="read: None when not read, never empty for unread."
    )
    attachment_urls: list[str] | None = Field(
        default=None, description="read: as children."
    )
    writer_id: str = Field(
        default="",
        description="read: the actor this node's own writes carry; empty when unread.",
    )
    state_history_read: bool = Field(
        default=False,
        description="read: True when the ticket's whole state history was read (OMN-28010).",
    )
    state_history: list[ModelTicketStateTransition] | None = Field(
        default=None,
        description=(
            "read: the ticket's state transitions, oldest first; empty when it never changed "
            "state, None when the history was not read."
        ),
    )
    state_history_unread_reason: str = Field(
        default="",
        description="read: exception type name when the history was not read.",
    )
    read_at: AwareDatetime | None = Field(
        default=None,
        exclude_if=_unset,
        description="read: when the ticket was read from Linear; set when max_age_s was above zero.",
    )
    age_s: float | None = Field(
        default=None,
        exclude_if=_unset,
        description="read: seconds since read_at; set with read_at.",
    )
    judged: ModelExpectedTicket | None = Field(
        default=None,
        exclude_if=_unset,
        description=(
            "judging read: what a Done may be judged on, from the answer that shows the "
            "state; left out when any part of it was not read."
        ),
    )
    comment_id: str = Field(default="", description="Created comment id (comment).")
    guard_path: str = Field(
        default="", description="The ticket-creation guard that admitted a create."
    )
    is_seam_ticket: bool = Field(default=False)
    interfaces_touched: list[str] = Field(default_factory=list)
    contract_completeness: str = Field(default="stub")
    validation_errors: list[str] = Field(default_factory=list)
    finding_codes: list[str] = Field(
        default_factory=list,
        description="The guard's own finding codes when it refused the request.",
    )
    description_body: str = Field(
        default="",
        description=(
            "The description sent to Linear (create) or read from it (read). Empty for "
            "every other operation: they answer with the two hashes and the lines added."
        ),
    )
    guarded_answer: EnumGuardedAnswer | None = Field(
        default=None,
        exclude_if=_unset,
        description=(
            "Set for a request that carried expected, and only then: not_written, "
            "reads_done or unresolved."
        ),
    )
    ok: bool = Field(
        default=True,
        description="False when the operation was refused; refusal then names why.",
    )
    refusal: str = Field(
        default="", description="The typed refusal reason, empty when ok."
    )
    description_sha256_before: str = Field(
        default="", description="SHA-256 of the description before the operation."
    )
    description_sha256_after: str = Field(
        default="", description="SHA-256 of the description after the operation."
    )
    lines_added: list[str] = Field(
        default_factory=list, description="The description lines the operation added."
    )
    dry_run: bool = Field(default=False)
    project_cleared: bool = Field(
        default=False,
        description="clear_project: the independent readback showed an explicit null project.",
    )
    cleared_ids: list[str] = Field(
        default_factory=list,
        description="repair_project: the tickets whose project was cleared and read back as null.",
    )
    candidate_ids: list[str] = Field(
        default_factory=list,
        description=(
            "repair_project: the tickets the listing found for the day, label and project; "
            "list_open: the identifiers of the project's tickets that are not completed or canceled."
        ),
    )
    batch: list[ModelTicketBatchEntry] = Field(
        default_factory=list,
        description="read_batch: one entry per requested ticket, in request order.",
    )
    first_texts: list[ModelTicketFirstText] | None = Field(
        default=None,
        exclude_if=_unset,
        description="read_first_text: one entry per requested ticket, in request order.",
    )
    skipped: list[str] = Field(
        default_factory=list,
        description="repair_project: '<id>: <reason>' for each listed ticket the recheck refused.",
    )
    matches: list[ModelTicketSearchEntry] = Field(
        default_factory=list,
        description="search: the tickets that matched, best match first, at most the request's limit.",
    )
    comments: list[ModelTicketCommentEntry] | None = Field(
        default=None,
        exclude_if=_unset,
        description="list_comments: the comments created after since, in every team.",
    )
    requirement_report: ModelRequirementReport | None = Field(
        default=None,
        exclude_if=_unset,
        description=(
            "create: what the ticket closer reads in the filed description. It never "
            "refuses a create (OMN-28564)."
        ),
    )
    comments_complete: bool | None = Field(
        default=None,
        exclude_if=_unset,
        description="list_comments: False when pages were left unread.",
    )
