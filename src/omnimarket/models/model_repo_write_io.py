# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed I/O of node_github_repo_write_effect (OMN-20912).

One request names one write operation; the effect answers with one completed
or one failed result. Each operation replaces one ``gh`` verb a lane ran:

- pr_create replaces ``gh pr create`` with POST /pulls.
- pr_edit replaces ``gh pr edit`` with PATCH /pulls/{n} and GraphQL draft.
- pr_ready replaces ``gh pr ready`` with GraphQL markPullRequestReadyForReview.
- pr_close replaces ``gh pr close`` with PATCH /pulls/{n} state=closed.
- pr_comment replaces ``gh pr comment`` with POST /issues/{n}/comments.
- pr_thread_reply replaces ``gh api --method POST
  /repos/{o}/{r}/pulls/{n}/comments/{id}/replies`` with the same POST: one reply
  on a pull request's review-comment thread.
- pr_thread_resolve replaces ``gh api graphql`` resolveReviewThread with the
  same GraphQL mutation, refused unless the thread has a reply from the fixing lane.
- pr_review_post replaces ``gh api --method POST /repos/{o}/{r}/pulls/{n}/reviews``
  with one COMMENT review pinned to the expected head.
- pr_label replaces ``gh api --method POST /repos/{o}/{r}/issues/{n}/labels`` with
  that POST for the labels to add and one DELETE per label to remove, each label
  allowed by the node's overlay.
- repo_variable_set / repo_variable_get replace ``gh variable set`` /
  ``gh variable get`` with the /actions/variables calls. The variable's value is
  never on the request: it is read from the file the node's overlay declares for
  the allowed name, and repository variables are never secrets.
- runner_list / runner_remove replace ``gh api /orgs/{o}/actions/runners`` /
  ``gh api --method DELETE /orgs/{o}/actions/runners/{id}``. The organizations
  and runner names a lane may act on are only the overlay's runner_removals
  entries; no runner name is in code.
- runner_group_get replaces ``gh api --method GET /orgs/{o}/actions/runner-groups/{id}``:
  it reads one runner group's settings and repositories. The organization and
  group id it may read are only the overlay's runner_group_reads entries.
- runner_group_member_add moves one named runner into a runner group (PUT
  /orgs/{o}/actions/runner-groups/{id}/runners/{runner_id}) and reads the
  group's members back; only an overlay runner_group_moves (organization,
  group id, runner name) entry is served. runner_group_member_list reads a
  group's members, for a runner_group_reads pair.
- org_secret_set sets one organization Actions secret with PUT
  /orgs/{o}/actions/secrets/{name}; repo_secret_set sets one repository Actions
  secret with PUT /repos/{o}/{r}/actions/secrets/{name}, only for an entry of the
  overlay's repo_secret_sets, and reads it back. The request names the secret and carries no
  value: the value is read from the secret store by the reference the node's
  overlay declares, sealed with a libsodium sealed box to the organization's
  public key, and sent only in that sealed form, which no result records.
- check_run_create posts a check result to /check-runs.
- commit_status_create posts one commit status to /statuses/{sha} for the single
  declared review-gate context, with a state of success or failure and the
  verdict link; a token can post a status where it cannot create a check run.
- required_context_apply adds one required status-check context to a branch's
  protection, only for a (repository, branch, context) the node's overlay
  allowlists.
- workflow_dispatch replaces ``gh workflow run`` with
  POST /actions/workflows/{w}/dispatches.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from omnimarket.events.pr_landing_github.model_github_quota_reading import (
    ModelGithubQuotaReading,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
)
from omnimarket.models.model_pr_duplicate_guard import validate_replaces
from omnimarket.models.model_repo_write_lease import (
    ModelRepoWriteLease,
)

# GitHub's own limits: a PR or comment body holds at most 65536 characters,
# a workflow_dispatch carries at most 10 inputs, a label name holds at
# most 50 characters, and a repository variable holds at most 48000
# characters.
MAX_BODY_CHARS = 65_536
MAX_DISPATCH_INPUTS = 10
MAX_LABEL_CHARS = 50
MAX_VARIABLE_CHARS = 48_000

#: The one commit-status context a commit_status_create may post: the review gate's.
COMMIT_STATUS_CONTEXT = "fable-review-gate"
#: The states a commit_status_create may carry; GitHub's pending and error are refused.
COMMIT_STATUS_STATES = ("success", "failure")

_SHA = r"^[0-9a-f]{40}$"
_REF = r"^[A-Za-z0-9._/-]+$"
_LABEL = r"^[A-Za-z0-9][A-Za-z0-9 ._:/-]*$"
_VARIABLE_NAME = r"^[A-Za-z_][A-Za-z0-9_]{0,99}$"
_RUNNER_NAME = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"


#: The ``github_identity`` key of a pr_edit that toggles draft; not an operation.
PR_EDIT_DRAFT_CREDENTIAL: Final = "pr_edit_draft"


class EnumRepoWriteOperation(StrEnum):
    """The write operations, named for the gh verb each replaces."""

    PR_CREATE = "pr_create"
    PR_EDIT = "pr_edit"
    PR_READY = "pr_ready"
    PR_CLOSE = "pr_close"
    PR_COMMENT = "pr_comment"
    PR_THREAD_REPLY = "pr_thread_reply"
    PR_THREAD_RESOLVE = "pr_thread_resolve"
    PR_REVIEW_POST = "pr_review_post"
    PR_LABEL = "pr_label"
    REPO_VARIABLE_SET = "repo_variable_set"
    REPO_VARIABLE_GET = "repo_variable_get"
    RUNNER_LIST = "runner_list"
    RUNNER_REMOVE = "runner_remove"
    RUNNER_GROUP_GET = "runner_group_get"
    RUNNER_GROUP_MEMBER_ADD = "runner_group_member_add"
    RUNNER_GROUP_MEMBER_LIST = "runner_group_member_list"
    ORG_SECRET_SET = "org_secret_set"
    REPO_SECRET_SET = "repo_secret_set"
    WORKFLOW_DISPATCH = "workflow_dispatch"
    CHECK_RUN_CREATE = "check_run_create"
    COMMIT_STATUS_CREATE = "commit_status_create"
    REQUIRED_CONTEXT_APPLY = "required_context_apply"


#: Fields only one operation reads. Every other operation's serialized request
#: leaves them out, so a field added for a new operation never changes the
#: envelope of an existing one: a runtime that predates the field forbids extra
#: inputs and would refuse the whole envelope for naming it, even as null.
_OPERATION_ONLY_FIELDS: Final[dict[EnumRepoWriteOperation, tuple[str, ...]]] = {
    EnumRepoWriteOperation.CHECK_RUN_CREATE: (
        "name",
        "head_sha",
        "status",
        "conclusion",
        "output",
    ),
    EnumRepoWriteOperation.COMMIT_STATUS_CREATE: (
        "commit_sha",
        "status_context",
        "status_state",
        "status_target_url",
        "status_description",
    ),
    EnumRepoWriteOperation.REQUIRED_CONTEXT_APPLY: (
        "protected_branch",
        "required_context",
    ),
    EnumRepoWriteOperation.PR_CREATE: ("replaces",),
    EnumRepoWriteOperation.PR_THREAD_REPLY: ("thread_comment_id",),
    EnumRepoWriteOperation.PR_THREAD_RESOLVE: ("review_thread_id",),
    EnumRepoWriteOperation.PR_LABEL: ("add_labels", "remove_labels"),
    EnumRepoWriteOperation.RUNNER_REMOVE: ("runner_name",),
    EnumRepoWriteOperation.RUNNER_GROUP_GET: ("runner_group_id",),
    EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD: ("runner_group_id", "runner_name"),
    EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_LIST: ("runner_group_id",),
    EnumRepoWriteOperation.ORG_SECRET_SET: ("secret_name",),
    EnumRepoWriteOperation.REPO_SECRET_SET: ("secret_name",),
}


def _field_owners() -> dict[str, tuple[EnumRepoWriteOperation, ...]]:
    """Each operation-only field with every operation that reads it."""
    owners: dict[str, tuple[EnumRepoWriteOperation, ...]] = {}
    for operation, names in _OPERATION_ONLY_FIELDS.items():
        for name in names:
            owners[name] = (*owners.get(name, ()), operation)
    return owners


class EnumRepoWriteMode(StrEnum):
    """dry_run plans the calls and sends nothing; enforce sends them."""

    DRY_RUN = "dry_run"
    ENFORCE = "enforce"


class EnumRepoWriteRefusal(StrEnum):
    """Why a write was refused or failed. No mutation follows a refusal."""

    QUOTA_FLOOR = "quota_floor"
    HEAD_MOVED = "head_moved"
    CLAIM_NOT_HELD = "claim_not_held"
    LEASE_FENCE_STALE = "lease_fence_stale"
    LEASE_EXPIRED = "lease_expired"
    LEASE_UNREADABLE = "lease_unreadable"
    CONTRACT_REQUIRED = "contract_required"
    LAB_PARITY_UNREADABLE = "lab_parity_unreadable"
    NOT_FOUND = "not_found"
    THREAD_NOT_REPLIED = "thread_not_replied"
    LABEL_NOT_ALLOWED = "label_not_allowed"
    REQUIRED_CONTEXT_NOT_ALLOWED = "required_context_not_allowed"
    VARIABLE_NOT_ALLOWED = "variable_not_allowed"
    VARIABLE_SOURCE_UNREADABLE = "variable_source_unreadable"
    RUNNER_NOT_ALLOWED = "runner_not_allowed"
    RUNNER_ONLINE = "runner_online"
    SECRET_REFUSED = "secret_refused"
    REPO_SECRET_NOT_ALLOWED = "repo_secret_not_allowed"
    ORG_SECRET_NOT_ALLOWED = "org_secret_not_allowed"
    ORG_SECRET_SOURCE_UNREADABLE = "org_secret_source_unreadable"
    GITHUB_REFUSED = "github_refused"
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    TRANSPORT_ERROR = "transport_error"
    IDEMPOTENCY_KEY_CONFLICT = "idempotency_key_conflict"
    READY_NOT_ALLOWED = "ready_not_allowed"


_PR_SCOPED = frozenset(
    {
        EnumRepoWriteOperation.PR_EDIT,
        EnumRepoWriteOperation.PR_READY,
        EnumRepoWriteOperation.PR_CLOSE,
        EnumRepoWriteOperation.PR_COMMENT,
        EnumRepoWriteOperation.PR_THREAD_REPLY,
        EnumRepoWriteOperation.PR_THREAD_RESOLVE,
        EnumRepoWriteOperation.PR_REVIEW_POST,
        EnumRepoWriteOperation.PR_LABEL,
    }
)
# State changes and reviews name the head they expect to act on.
_HEAD_REQUIRED = frozenset(
    {
        EnumRepoWriteOperation.PR_EDIT,
        EnumRepoWriteOperation.PR_READY,
        EnumRepoWriteOperation.PR_CLOSE,
        EnumRepoWriteOperation.PR_REVIEW_POST,
        EnumRepoWriteOperation.PR_LABEL,
    }
)


def parse_claim_stamp(stamp: str) -> datetime:
    """A claim timestamp as the claim registry writes it, naive meaning UTC."""
    parsed = datetime.fromisoformat(stamp.rstrip("Z"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


class ModelRepoWriteClaim(BaseModel):
    """The PR claim a caller took, carried on a pr_close command (OMN-21067).

    The claim file lives in the caller's claim registry, on the caller's host;
    the effect runs elsewhere and cannot read it. The caller reads its own
    claim and sends these fields, the ones the registry records when a claim
    is taken. The effect checks them against the request and the clock; the
    claim registry it can read still decides when it holds a claim on the PR.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr_key: str = Field(min_length=1, description="Canonical lowercase org/repo#n.")
    lane_id: str = Field(min_length=1, description="The lane that took the claim.")
    claimed_by_run: str = Field(min_length=1, description="The run it was taken under.")
    action: str = Field(min_length=1, description="What the holder is doing.")
    claimed_at: str = Field(min_length=1, description="UTC time the claim was taken.")
    last_heartbeat_at: str | None = Field(
        default=None, description="UTC time of the last heartbeat, when it has one."
    )

    @model_validator(mode="after")
    def _timestamps_parse(self) -> ModelRepoWriteClaim:
        for name in ("claimed_at", "last_heartbeat_at"):
            stamp = getattr(self, name)
            if stamp is None:
                continue
            try:
                parse_claim_stamp(stamp)
            except ValueError as exc:
                raise ValueError(f"{name} {stamp!r} is not a UTC timestamp") from exc
        return self

    @property
    def latest_stamp(self) -> datetime:
        """The later of the claim time and the last heartbeat."""
        stamps = [parse_claim_stamp(self.claimed_at)]
        if self.last_heartbeat_at is not None:
            stamps.append(parse_claim_stamp(self.last_heartbeat_at))
        return max(stamps)


class ModelCheckRunOutput(BaseModel):
    """GitHub check output; both title and Markdown summary are required."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(min_length=1)
    summary: str = Field(max_length=MAX_BODY_CHARS)


class ModelRepoWriteRunner(BaseModel):
    """One self-hosted runner an organization has registered on GitHub.

    ``runner_list`` answers with these; ``runner_remove`` finds the one it
    removes among them. Names are not secret.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int = Field(gt=0, description="The id the DELETE endpoint names.")
    name: str = Field(min_length=1, description="The runner's registered name.")
    status: str = Field(
        min_length=1,
        description="GitHub's registration status: online, offline, ...",
    )
    busy: bool = Field(description="True while the runner is running a job.")
    labels: tuple[str, ...] = Field(
        default=(), description="The names of the labels the runner registered with."
    )


class ModelRepoWriteRequest(BaseModel):
    """One write operation against one repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    operation: EnumRepoWriteOperation
    repo: str = Field(pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
    idempotency_key: str = Field(
        min_length=8,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="Stable per intended write; a retried command with the same "
        "key does not write twice.",
    )
    requested_by_lane: str = Field(
        min_length=1, max_length=128, description="The lane asking for the write."
    )
    requested_by_run: str | None = Field(
        default=None,
        min_length=1,
        description="pr_close: the run id the claim was taken under.",
    )
    claim: ModelRepoWriteClaim | None = Field(
        default=None,
        description="pr_close: the claim the caller took, read from the caller's "
        "own registry and carried here because the effect cannot read that "
        "directory. Without one, the effect's own registry must hold the claim.",
    )
    lease: ModelRepoWriteLease | None = Field(
        default=None,
        description="The lease the command acts under; the effect refuses the "
        "write unless the fence port answers ok and the lease outlives the "
        "effect's deadline.",
    )
    pr_number: int | None = Field(default=None, gt=0)
    expected_head_sha: str | None = Field(
        default=None,
        pattern=_SHA,
        description="The head the caller expects; a moved head is refused with "
        "head_moved before any mutation. Required by pr_edit, pr_ready, "
        "pr_close and pr_review_post; checked against the branch tip for pr_create and "
        "workflow_dispatch when given.",
    )
    title: str | None = Field(default=None, min_length=1, max_length=256)
    body: str | None = Field(default=None, max_length=MAX_BODY_CHARS)
    head: str | None = Field(default=None, pattern=_REF, description="pr_create.")
    base: str | None = Field(default=None, pattern=_REF)
    draft: bool | None = None
    workflow: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_.-]+$",
        description="workflow_dispatch: a workflow file name (ci.yml) or id.",
    )
    ref: str | None = Field(
        default=None, pattern=_REF, description="workflow_dispatch: the ref to run."
    )
    inputs: dict[str, str] = Field(default_factory=dict)
    name: str | None = Field(
        default=None, min_length=1, description="check_run_create: check name."
    )
    head_sha: str | None = Field(
        default=None, pattern=_SHA, description="check_run_create: commit to report on."
    )
    status: Literal["queued", "in_progress", "completed"] | None = None
    conclusion: (
        Literal[
            "action_required",
            "cancelled",
            "failure",
            "neutral",
            "success",
            "skipped",
            "timed_out",
        ]
        | None
    ) = None
    output: ModelCheckRunOutput | None = None
    commit_sha: str | None = Field(
        default=None,
        pattern=_SHA,
        description="commit_status_create: the full commit sha the status is on; "
        "an empty or short sha is refused.",
    )
    status_context: Literal["fable-review-gate"] | None = Field(
        default=None,
        description="commit_status_create: the status context; only the review "
        "gate's fable-review-gate is accepted.",
    )
    status_state: Literal["success", "failure"] | None = Field(
        default=None,
        description="commit_status_create: success or failure; any other state "
        "is refused.",
    )
    status_target_url: str | None = Field(
        default=None,
        pattern=r"^https://\S+$",
        max_length=2048,
        description="commit_status_create: the link to the verdict.",
    )
    status_description: str | None = Field(
        default=None,
        min_length=1,
        max_length=140,
        description="commit_status_create: GitHub holds at most 140 characters.",
    )
    protected_branch: str | None = Field(
        default=None,
        pattern=_REF,
        description="required_context_apply: the branch whose protection gains the context.",
    )
    required_context: str | None = Field(
        default=None,
        min_length=1,
        max_length=200,
        description="required_context_apply: the status-check context to require.",
    )
    thread_comment_id: int | None = Field(
        default=None,
        gt=0,
        description="pr_thread_reply: the id of the review comment that starts "
        "the thread, the first comment of the thread.",
    )
    review_thread_id: str | None = Field(
        default=None,
        pattern=r"^PRRT_[A-Za-z0-9_-]+$",
        description="pr_thread_resolve: the GraphQL node id of the review thread "
        "(`onex scm pr-threads` lists them). Refused unless the thread already "
        "has a reply from the fixing lane.",
    )
    add_labels: tuple[str, ...] | None = Field(
        default=None,
        min_length=1,
        description="pr_label: the labels to add to the PR.",
    )
    remove_labels: tuple[str, ...] | None = Field(
        default=None,
        min_length=1,
        description="pr_label: the labels to remove from the PR.",
    )
    variable_name: str | None = Field(
        default=None,
        pattern=_VARIABLE_NAME,
        description="repo_variable_set / repo_variable_get: the repository "
        "variable's name; its value is never on the request, it comes from the "
        "overlay's declared source.",
    )
    runner_name: str | None = Field(
        default=None,
        pattern=_RUNNER_NAME,
        description="runner_remove: the runner's registered name; the pair "
        "(repository's organization, runner_name) must be an entry of the "
        "overlay's runner_removals, and the runner must be offline and idle "
        "before it is deleted. runner_group_member_add: the runner to move; "
        "(organization, runner_group_id, runner_name) must be a "
        "runner_group_moves entry.",
    )
    secret_name: str | None = Field(
        default=None,
        pattern=_VARIABLE_NAME,
        description="org_secret_set: the organization Actions secret's name; "
        "the pair (repository's organization, secret_name) must be an entry of "
        "the overlay's org_secret_sets. repo_secret_set: the pair (repo, "
        "secret_name) must be an entry of repo_secret_sets. The request carries "
        "no value: it is read from the secret store by the entry's declared "
        "reference.",
    )
    runner_group_id: int | None = Field(
        default=None,
        gt=0,
        description="runner_group_get, runner_group_member_list: the runner "
        "group's id; the pair (repository's organization, runner_group_id) "
        "must be an entry of the overlay's runner_group_reads. "
        "runner_group_member_add: the group the runner is moved into, bounded "
        "by runner_group_moves.",
    )
    replaces: tuple[str, ...] | None = Field(
        default=None,
        min_length=1,
        description="pr_create: pull requests of the same repository, as OWNER/REPO#N, that this change "
        "replaces. The duplicate check read each one's state itself and set aside only the overlaps it alone "
        "introduced; the write carries the list so the handoff and landing sides can read it. None leaves the "
        "field out of the envelope.",
    )
    claims_dir: str | None = Field(
        default=None,
        min_length=1,
        description="pr_close: a directory node_pr_claim_registry_effect keeps "
        "claims in, as the effect's runtime sees it. Not the caller's directory.",
    )
    dry_run: bool = Field(
        default=False,
        description="Force dry_run even where the contract's mode is enforce.",
    )
    writer_app_only: bool = Field(
        default=False,
        description="pr_comment: send only as the writer App. When the App's id or "
        "key does not resolve the write is refused credential_unavailable and no "
        "person's token is read. False leaves the field out of the envelope.",
    )

    @field_validator("replaces")
    @classmethod
    def _replaces_are_pull_request_refs(
        cls, value: tuple[str, ...] | None
    ) -> tuple[str, ...] | None:
        return None if value is None else validate_replaces(value)

    @field_validator("add_labels", "remove_labels")
    @classmethod
    def _labels_are_valid(cls, value: tuple[str, ...] | None) -> tuple[str, ...] | None:
        if value is None:
            return None
        for label in value:
            if not label:
                raise ValueError("label must be a non-empty string")
            if len(label) > MAX_LABEL_CHARS:
                raise ValueError(
                    f"label {label!r} exceeds {MAX_LABEL_CHARS} characters"
                )
            if not re.fullmatch(_LABEL, label):
                raise ValueError(f"label {label!r} does not match {_LABEL!r}")
        return value

    @model_validator(mode="after")
    def _operation_fields(self) -> ModelRepoWriteRequest:
        op = self.operation
        if self.writer_app_only and op is not EnumRepoWriteOperation.PR_COMMENT:
            raise ValueError("writer_app_only is read only by pr_comment")
        missing: list[str] = []
        if op in _PR_SCOPED and self.pr_number is None:
            missing.append("pr_number")
        if op in _HEAD_REQUIRED and self.expected_head_sha is None:
            missing.append("expected_head_sha")
        if op is EnumRepoWriteOperation.PR_CREATE:
            missing += [
                n
                for n, v in (
                    ("head", self.head),
                    ("base", self.base),
                    ("title", self.title),
                )
                if v is None
            ]
        if (
            op
            in (
                EnumRepoWriteOperation.PR_COMMENT,
                EnumRepoWriteOperation.PR_THREAD_REPLY,
                EnumRepoWriteOperation.PR_REVIEW_POST,
            )
            and not self.body
        ):
            missing.append("body")
        if (
            op is EnumRepoWriteOperation.PR_THREAD_REPLY
            and self.thread_comment_id is None
        ):
            missing.append("thread_comment_id")
        if (
            op is EnumRepoWriteOperation.PR_THREAD_RESOLVE
            and self.review_thread_id is None
        ):
            missing.append("review_thread_id")
        if op is EnumRepoWriteOperation.PR_CLOSE and self.requested_by_run is None:
            missing.append("requested_by_run")
        if op is EnumRepoWriteOperation.PR_LABEL:
            if self.add_labels is None and self.remove_labels is None:
                raise ValueError(
                    "pr_label requires at least one of add_labels, remove_labels"
                )
            if self.add_labels and self.remove_labels:
                both = set(self.add_labels) & set(self.remove_labels)
                if both:
                    raise ValueError(
                        f"pr_label label(s) {sorted(both)!r} are in both add_labels and remove_labels"
                    )
        if op in (
            EnumRepoWriteOperation.REPO_VARIABLE_SET,
            EnumRepoWriteOperation.REPO_VARIABLE_GET,
        ):
            if self.variable_name is None:
                missing.append("variable_name")
        elif self.variable_name is not None:
            raise ValueError(
                "variable_name is read only by repo_variable_set and repo_variable_get"
            )
        if (
            op
            in (
                EnumRepoWriteOperation.ORG_SECRET_SET,
                EnumRepoWriteOperation.REPO_SECRET_SET,
            )
            and self.secret_name is None
        ):
            missing.append("secret_name")
        if (
            op
            in (
                EnumRepoWriteOperation.RUNNER_REMOVE,
                EnumRepoWriteOperation.RUNNER_GROUP_MEMBER_ADD,
            )
            and self.runner_name is None
        ):
            missing.append("runner_name")
        if op in _field_owners()["runner_group_id"] and self.runner_group_id is None:
            missing.append("runner_group_id")
        if op is EnumRepoWriteOperation.WORKFLOW_DISPATCH:
            missing += [
                n
                for n, v in (("workflow", self.workflow), ("ref", self.ref))
                if v is None
            ]
        if op is EnumRepoWriteOperation.CHECK_RUN_CREATE:
            missing += [
                n
                for n, v in (
                    ("name", self.name),
                    ("head_sha", self.head_sha),
                    ("status", self.status),
                )
                if v is None
            ]
            if self.status == "completed" and self.conclusion is None:
                missing.append("conclusion")
            if self.conclusion is not None and self.status != "completed":
                raise ValueError(
                    "check_run_create conclusion requires status completed"
                )
        if op is EnumRepoWriteOperation.COMMIT_STATUS_CREATE:
            missing += [
                n
                for n, v in (
                    ("commit_sha", self.commit_sha),
                    ("status_context", self.status_context),
                    ("status_state", self.status_state),
                    ("status_target_url", self.status_target_url),
                )
                if v is None
            ]
        if op is EnumRepoWriteOperation.REQUIRED_CONTEXT_APPLY:
            missing += [
                n
                for n, v in (
                    ("protected_branch", self.protected_branch),
                    ("required_context", self.required_context),
                )
                if v is None
            ]
        for field_name, owners in _field_owners().items():
            if op not in owners and getattr(self, field_name) is not None:
                raise ValueError(
                    f"{field_name} is read only by "
                    f"{', '.join(owner.value for owner in owners)}"
                )
        if missing:
            raise ValueError(f"operation {op.value!r} requires {', '.join(missing)}")
        if op is EnumRepoWriteOperation.PR_EDIT and all(
            v is None for v in (self.title, self.body, self.base, self.draft)
        ):
            raise ValueError("pr_edit needs at least one of title, body, base, draft")
        if len(self.inputs) > MAX_DISPATCH_INPUTS:
            raise ValueError(
                f"workflow_dispatch takes at most {MAX_DISPATCH_INPUTS} inputs"
            )
        if self.inputs and op is not EnumRepoWriteOperation.WORKFLOW_DISPATCH:
            raise ValueError("inputs is read only by workflow_dispatch")
        return self

    @model_serializer(mode="wrap")
    def _leave_out_other_operations_fields(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, Any]:
        """Serialize only the fields this request's operation can carry."""
        data: dict[str, Any] = handler(self)
        if self.lease is None:
            data.pop("lease", None)
        if self.replaces is None:
            data.pop("replaces", None)
        if not self.writer_app_only:
            data.pop("writer_app_only", None)
        if self.operation not in (
            EnumRepoWriteOperation.REPO_VARIABLE_SET,
            EnumRepoWriteOperation.REPO_VARIABLE_GET,
        ):
            data.pop("variable_name", None)
        for field_name, owners in _field_owners().items():
            if self.operation not in owners:
                data.pop(field_name, None)
        return data

    @property
    def pr_key(self) -> str:
        """The claim registry's canonical key, lowercase org/repo#number."""
        return f"{self.repo.lower()}#{self.pr_number}"

    @property
    def credential_operation(self) -> str:
        """The key ``github_identity`` is read with to pick this write's identity.

        The operation's own name, except a ``pr_edit`` that toggles draft: that
        mutation is GraphQL and needs a permission the writer App lacks, so it
        carries ``pr_edit_draft`` (OMN-27927) and a title, body or base edit stays
        on the App.
        """
        if self.operation is EnumRepoWriteOperation.PR_EDIT and self.draft is not None:
            return PR_EDIT_DRAFT_CREDENTIAL
        return self.operation.value


class _ModelRepoWriteResultBase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    operation: EnumRepoWriteOperation
    repo: str
    mode: EnumRepoWriteMode
    idempotency_key: str
    requested_by_lane: str
    pr_number: int | None = None
    requests: tuple[ModelGithubHttpRequest, ...] = Field(
        default=(),
        description="The requests sent (enforce) or planned (dry_run), in order.",
    )
    http_statuses: tuple[int, ...] = ()
    quota: ModelGithubQuotaReading | None = None


class ModelRepoWriteRunnerGroup(BaseModel):
    """The runner group a runner_group_get read returned."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str
    allows_public_repositories: bool
    restricted_to_workflows: bool
    selected_workflows: tuple[str, ...]
    repositories: tuple[str, ...]


class ModelRepoWriteCompleted(_ModelRepoWriteResultBase):
    """The write ran (or, in dry_run, the calls it would make)."""

    outcome: Literal["completed"] = "completed"
    replayed: bool = Field(
        default=False,
        description="True when the write had already happened: the same "
        "idempotency key, an open PR for the head, a comment or review carrying the key, "
        "or a PR already in the asked-for state. Nothing was written again.",
    )
    html_url: str | None = None
    head_sha: str | None = None
    comment_id: int | None = None
    review_id: int | None = Field(default=None, gt=0)
    check_run_id: int | None = Field(default=None, gt=0)
    commit_status_id: int | None = Field(
        default=None,
        gt=0,
        description="commit_status_create only: the id of the status GitHub created.",
    )
    required_context_applied: bool | None = Field(
        default=None,
        description="required_context_apply only: True after the context was added, "
        "False (with replayed) when the branch already required it.",
    )
    variable_name: str | None = None
    variable_value: str | None = Field(
        default=None, description="repo_variable_get only; variables are non-secret."
    )
    variable_digest: str | None = Field(
        default=None, description="sha256 hex of the value written or read."
    )
    variable_in_sync: bool | None = Field(
        default=None,
        description="repo_variable_get: the value equals the declared source's; "
        "None when the source cannot be read.",
    )
    runners: tuple[ModelRepoWriteRunner, ...] | None = Field(
        default=None,
        description="runner_list only: every self-hosted runner the "
        "organization has registered; names are not secret.",
    )
    runner_name: str | None = Field(
        default=None,
        description="runner_remove, runner_group_member_add: the runner name "
        "the command asked to remove or move.",
    )
    runner_removed: bool | None = Field(
        default=None,
        description="runner_remove only: False (with replayed) when no runner "
        "of that name was registered, True after the DELETE.",
    )
    runner_group_members: tuple[ModelRepoWriteRunner, ...] | None = Field(
        default=None,
        description="runner_group_member_add and runner_group_member_list: "
        "the group's members as read from GitHub.",
    )
    runner_moved: bool | None = Field(
        default=None,
        description="runner_group_member_add only: False (with replayed) when "
        "the runner was already a member, True after the PUT and the read back.",
    )
    runner_group: ModelRepoWriteRunnerGroup | None = Field(
        default=None,
        description="runner_group_get only: the runner group, its settings and "
        "its repositories, as the organization reports them.",
    )
    secret_name: str | None = Field(
        default=None,
        description="org_secret_set / repo_secret_set only: the name of the secret "
        "set. Never its value, its sealed form or a digest of either.",
    )
    secret_key_id: str | None = Field(
        default=None,
        description="org_secret_set / repo_secret_set only: the id of the public key "
        "the value was sealed to; GitHub returns no value, so this and the "
        "idempotency key are the replay record.",
    )
    secret_updated_at: str | None = Field(
        default=None,
        description="repo_secret_set only: the updated_at GitHub reports for the "
        "secret on the read-back after the PUT.",
    )
    secret_store_entry: str | None = Field(
        default=None,
        description="repo_secret_set dry run only: the name of the store entry "
        "a real write would read. Never a value.",
    )
    notes: tuple[str, ...] = Field(
        default=(),
        description="pr_create only: what the contract precondition could not judge "
        "and let pass, for example an unreadable parent ticket list.",
    )


class ModelRepoWriteFailed(_ModelRepoWriteResultBase):
    """The write was refused or failed; no mutation followed a refusal.

    ``terminal_failure_cause`` is the field the runtime's failure-terminal
    guard reads (omnibase_infra ``resolve_terminal_verdict``): a returned model
    carrying a cause is published on the contract's declared failure terminal.
    It always equals ``reason``.
    """

    outcome: Literal["failed"] = "failed"
    reason: EnumRepoWriteRefusal
    terminal_failure_cause: EnumRepoWriteRefusal | None = None
    detail: str = Field(min_length=1)
    http_status: int | None = None
    retry_after_seconds: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _cause_is_the_reason(cls, data: object) -> object:
        if isinstance(data, dict) and data.get("terminal_failure_cause") is None:
            return {**data, "terminal_failure_cause": data.get("reason")}
        return data

    @model_validator(mode="after")
    def _cause_matches(self) -> ModelRepoWriteFailed:
        if self.terminal_failure_cause is not self.reason:
            raise ValueError("terminal_failure_cause must equal reason")
        return self


__all__: list[str] = [
    "MAX_BODY_CHARS",
    "MAX_DISPATCH_INPUTS",
    "MAX_VARIABLE_CHARS",
    "PR_EDIT_DRAFT_CREDENTIAL",
    "EnumRepoWriteMode",
    "EnumRepoWriteOperation",
    "EnumRepoWriteRefusal",
    "ModelCheckRunOutput",
    "ModelRepoWriteClaim",
    "ModelRepoWriteCompleted",
    "ModelRepoWriteFailed",
    "ModelRepoWriteRequest",
    "ModelRepoWriteRunner",
    "ModelRepoWriteRunnerGroup",
    "parse_claim_stamp",
]
