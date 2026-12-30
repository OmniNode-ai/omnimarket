# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared GitHub gateway request and result models for cross-node callers.

A single request model selects one read *operation*; each operation returns its
own typed result shape (a Pydantic-discriminated union keyed on ``operation``).
Callers never receive a bare ``dict`` — every operation resolves to a concrete,
small typed object suitable for a verify-before-accept loop.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from omnimarket.models.model_gateway_node_skew import GatewayNotFoundError


class EnumGithubGatewayOperation(StrEnum):
    """The read operations this gateway supports.

    The last six (OMN-20912) cover the reads lanes made with ``gh run list``,
    ``gh run view``, job logs, ``gh run download``, ``gh pr view`` for text and
    comments, and ``gh release list``.
    """

    PR_STATUS = "pr_status"
    CI_CHECKS = "ci_checks"
    OPEN_PRS_LIST = "open_prs_list"
    BRANCH_PROTECTION = "branch_protection"
    REVIEW_GATE = "review_gate"
    MERGE_COMMIT_SHA = "merge_commit_sha"
    TICKET_REF = "ticket_ref"
    WORKFLOW_RUNS = "workflow_runs"
    RUN_JOBS = "run_jobs"
    JOB_LOG_TAIL = "job_log_tail"
    # OMN-23308: one named job's log, filled into the host-shared cache on a miss
    # and returned; the same result shape as job_log_tail.
    JOB_LOG_FILL = "job_log_fill"
    ARTIFACTS = "artifacts"
    PR_TEXT = "pr_text"
    RELEASES = "releases"
    # OMN-20977: every PR's head commit and merge outcome, the read the worktree
    # prune tools made with `gh pr list --state merged --json headRefName,headRefOid`.
    PR_HEADS = "pr_heads"
    # OMN-21146
    COMMIT_CHECK_RUNS = "commit_check_runs"
    # The statuses posted on a commit (the review gate's fable-review-gate is one).
    COMMIT_STATUSES = "commit_statuses"
    MERGED_PR = "merged_pr"
    # The review threads of a PR, with the resolved state only GraphQL reports.
    PR_REVIEW_THREADS = "pr_review_threads"
    # OMN-22654: every open PR's head, base, title and fix markers, the read the
    # duplicate-fix guard makes on a host that has no PR watcher state.
    OPEN_PR_FACTS = "open_pr_facts"
    # OMN-24187: one file's text at one commit (the contents API); dod_verify's read of a contract at a PR head the clone does not hold.
    REPO_FILE = "repo_file"
    # The open code-scanning alerts of one ref: a pull request's merge ref or a branch.
    CODE_SCANNING_ALERTS = "code_scanning_alerts"
    # OMN-21146: the reads of the ticket node's close path (node_dod_verify).
    PR_HEAD_FACTS = "pr_head_facts"
    PR_FILES = "pr_files"
    COMMIT_PARENTS = "commit_parents"
    MERGED_PR_SEARCH = "merged_pr_search"
    REQUIRED_CONTEXTS = "required_contexts"
    COMMIT_CHECK_ROLLUP = "commit_check_rollup"
    CHECK_RUN_ANNOTATIONS = "check_run_annotations"


# Operations that read one job's log and take its window fields.
_JOB_LOG_OPERATIONS: frozenset[EnumGithubGatewayOperation] = frozenset(
    {EnumGithubGatewayOperation.JOB_LOG_TAIL, EnumGithubGatewayOperation.JOB_LOG_FILL}
)

# Operations scoped to a single PR require ``pr_number``.
_PR_SCOPED_OPERATIONS: frozenset[EnumGithubGatewayOperation] = frozenset(
    {
        EnumGithubGatewayOperation.PR_STATUS,
        EnumGithubGatewayOperation.CI_CHECKS,
        EnumGithubGatewayOperation.REVIEW_GATE,
        EnumGithubGatewayOperation.MERGE_COMMIT_SHA,
        EnumGithubGatewayOperation.TICKET_REF,
        EnumGithubGatewayOperation.PR_TEXT,
        EnumGithubGatewayOperation.MERGED_PR,
        EnumGithubGatewayOperation.PR_REVIEW_THREADS,
        EnumGithubGatewayOperation.PR_HEAD_FACTS,
        EnumGithubGatewayOperation.PR_FILES,
    }
)
# Operations scoped to one workflow run require ``run_id``.
_RUN_SCOPED_OPERATIONS: frozenset[EnumGithubGatewayOperation] = frozenset(
    {
        EnumGithubGatewayOperation.RUN_JOBS,
        EnumGithubGatewayOperation.ARTIFACTS,
    }
)

# Bounds. A caller names a smaller bound; it can never name a larger one. Every
# result travels as one bus event, so the byte caps stay well under a broker's
# default 1 MiB message size even after base64 (4/3).
DEFAULT_LIST_LIMIT = 30
MAX_LIST_LIMIT = 300
DEFAULT_LOG_TAIL_BYTES = 16 * 1024
MAX_LOG_TAIL_BYTES = 64 * 1024
DEFAULT_ARTIFACT_MAX_BYTES = 256 * 1024
MAX_ARTIFACT_MAX_BYTES = 512 * 1024
# A PR body or comment longer than this is cut, and flagged as cut.
MAX_TEXT_CHARS = 16 * 1024


class ModelGithubGatewayRequest(BaseModel):
    """Input contract: pick one read operation against a repo (and maybe a PR)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumGithubGatewayOperation = Field(
        ..., description="Which read operation to run."
    )
    repo: str = Field(
        ...,
        description="GitHub repo slug (org/name).",
        pattern=r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$",
    )
    pr_number: int | None = Field(
        default=None,
        description=(
            "PR number; required for PR-scoped operations; code_scanning_alerts reads "
            "that pull request's merge ref (give this or branch, not both); ignored otherwise."
        ),
        gt=0,
    )
    run_id: int | None = Field(
        default=None,
        gt=0,
        description="Workflow run id; required by run_jobs and artifacts.",
    )
    job_id: int | None = Field(
        default=None,
        gt=0,
        description="Job id; required by job_log_tail and job_log_fill.",
    )
    cache_only: bool = Field(
        default=False,
        description="job_log_tail: refuse a cache miss without resolving credentials or making HTTP calls.",
    )
    fill_on_miss: bool = Field(
        default=False,
        description="job_log_tail: on a cache miss, download that one job's log inside the gateway's declared miss-fill budget instead of refusing.",
    )
    artifact_id: int | None = Field(
        default=None,
        gt=0,
        description="artifacts only: also fetch this artifact's archive, bounded.",
    )
    branch: str | None = Field(
        default=None,
        min_length=1,
        description=(
            "workflow_runs: runs on this branch; pr_heads: PRs from this head branch; "
            "code_scanning_alerts: alerts on this branch (give this or pr_number, not both)."
        ),
    )
    head_sha: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{40}$",
        description=(
            "workflow_runs: runs at this head commit; pr_heads: PRs whose head is this commit; "
            "commit_check_runs and commit_statuses: required commit to read."
        ),
    )
    check_name: str | None = Field(
        default=None,
        min_length=1,
        description="commit_check_runs only: keep check runs of this name",
    )
    include_output: bool = Field(
        default=False,
        description=(
            "commit_check_runs only: also return each check run's output summary "
            "(cut at MAX_TEXT_CHARS); off by default so a plain read stays small."
        ),
    )
    workflow: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_.-]+$",
        description="workflow_runs only: a workflow file name (ci.yml) or id.",
    )
    event: str | None = Field(
        default=None,
        pattern=r"^[a-z_]+$",
        description="workflow_runs only: the triggering event (push, pull_request, ...).",
    )
    status: str | None = Field(
        default=None,
        pattern=r"^[a-z_]+$",
        description="workflow_runs only: a run status or conclusion (completed, failure, ...).",
    )
    limit: int = Field(
        default=DEFAULT_LIST_LIMIT,
        ge=1,
        le=MAX_LIST_LIMIT,
        description="Most items a list read returns; the node pages internally.",
    )
    tail_bytes: int = Field(
        default=DEFAULT_LOG_TAIL_BYTES,
        ge=1,
        le=MAX_LOG_TAIL_BYTES,
        description="job_log_tail only: bytes kept from the end of the log.",
    )
    # OMN-17427: a window of the log, or of one step's region, instead of its tail.
    offset_bytes: int | None = Field(
        default=None,
        ge=0,
        description="job_log_tail only: start the window at this byte of the log or step.",
    )
    length_bytes: int | None = Field(
        default=None,
        ge=1,
        le=MAX_LOG_TAIL_BYTES,
        description="job_log_tail only: window size for an offset or step read.",
    )
    step: str | None = Field(
        default=None,
        min_length=1,
        description="job_log_tail only: read the region of the step with this exact name.",
    )
    max_bytes: int = Field(
        default=DEFAULT_ARTIFACT_MAX_BYTES,
        ge=1,
        le=MAX_ARTIFACT_MAX_BYTES,
        description="artifacts only: largest archive fetched; larger is refused.",
    )
    file_path: str | None = Field(
        default=None,
        max_length=512,
        description="repo_file only: the repo-relative path of the file to read.",
    )
    ticket_id: str | None = Field(
        default=None,
        pattern=r"^[A-Z][A-Z0-9]*-\d+$",
        description="merged_pr_search only: the ticket id the PRs are searched for.",
    )
    check_run_id: int | None = Field(
        default=None,
        gt=0,
        description="check_run_annotations only: the check run to read.",
    )
    correlation_id: UUID = Field(
        default_factory=uuid4,
        description="Correlation ID flowing through the pipeline (auto if omitted).",
    )

    @model_serializer(mode="wrap")
    def _omit_fields_a_read_does_not_use(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        """Leave off the wire what a read does not use.

        A node that predates ``file_path`` (OMN-24187) or ``include_output``
        refuses every request carrying it (``extra_forbid``), so a null
        ``file_path`` or an off ``include_output`` must not be sent.
        """
        data: dict[str, object] = dict(handler(self))
        for name in ("file_path", "ticket_id", "check_run_id"):
            if data.get(name) is None:
                data.pop(name, None)
        if data.get("include_output") is False:
            data.pop("include_output")
        return data

    @model_validator(mode="after")
    def _require_scope_fields(self) -> ModelGithubGatewayRequest:
        if self.operation in _PR_SCOPED_OPERATIONS and self.pr_number is None:
            raise ValueError(
                f"operation {self.operation.value!r} requires pr_number to be set."
            )
        if self.operation in _RUN_SCOPED_OPERATIONS and self.run_id is None:
            raise ValueError(
                f"operation {self.operation.value!r} requires run_id to be set."
            )
        if self.operation in _JOB_LOG_OPERATIONS and self.job_id is None:
            raise ValueError(
                f"operation {self.operation.value!r} requires job_id to be set."
            )
        if (
            self.operation is EnumGithubGatewayOperation.JOB_LOG_FILL
            and self.cache_only
        ):
            raise ValueError(
                "operation 'job_log_fill' downloads on a miss and cannot be cache_only."
            )
        if self.fill_on_miss:
            if self.operation is not EnumGithubGatewayOperation.JOB_LOG_TAIL:
                raise ValueError("fill_on_miss is supported only for job_log_tail.")
            if self.cache_only:
                raise ValueError("fill_on_miss and cache_only are exclusive.")
        if (
            self.operation is EnumGithubGatewayOperation.COMMIT_CHECK_RUNS
            and self.head_sha is None
        ):
            raise ValueError(
                "operation 'commit_check_runs' requires head_sha to be set."
            )
        for operation, name, value in (
            (EnumGithubGatewayOperation.COMMIT_PARENTS, "head_sha", self.head_sha),
            (EnumGithubGatewayOperation.COMMIT_CHECK_ROLLUP, "head_sha", self.head_sha),
            (EnumGithubGatewayOperation.MERGED_PR_SEARCH, "ticket_id", self.ticket_id),
            (EnumGithubGatewayOperation.REQUIRED_CONTEXTS, "branch", self.branch),
            (
                EnumGithubGatewayOperation.CHECK_RUN_ANNOTATIONS,
                "check_run_id",
                self.check_run_id,
            ),
        ):
            if self.operation is operation and value is None:
                raise ValueError(
                    f"operation {operation.value!r} requires {name} to be set."
                )
        if (
            self.operation is EnumGithubGatewayOperation.COMMIT_STATUSES
            and self.head_sha is None
        ):
            raise ValueError("operation 'commit_statuses' requires head_sha to be set.")
        if self.operation is EnumGithubGatewayOperation.CODE_SCANNING_ALERTS and (
            self.pr_number is None
        ) == (self.branch is None):
            raise ValueError(
                "operation 'code_scanning_alerts' requires exactly one of "
                "pr_number and branch to be set."
            )
        if (
            self.artifact_id is not None
            and self.operation is not EnumGithubGatewayOperation.ARTIFACTS
        ):
            raise ValueError("artifact_id is read only by the artifacts operation.")
        if self.operation is EnumGithubGatewayOperation.REPO_FILE:
            if self.file_path is None or (self.head_sha is None) == (
                self.branch is None
            ):
                raise ValueError(
                    "operation 'repo_file' requires file_path and exactly one of "
                    "head_sha and branch to be set."
                )
            if self.file_path.startswith("/") or ".." in self.file_path.split("/"):
                raise ValueError(
                    "file_path must be a repo-relative path with no '..' segment."
                )
        elif self.file_path is not None:
            raise ValueError("file_path is read only by the repo_file operation.")
        window = {
            "offset_bytes": self.offset_bytes,
            "length_bytes": self.length_bytes,
            "step": self.step,
        }
        given = [name for name, value in window.items() if value is not None]
        if given and self.operation not in _JOB_LOG_OPERATIONS:
            raise ValueError(
                f"{', '.join(given)} read only by the job_log_tail and "
                "job_log_fill operations."
            )
        if (
            self.length_bytes is not None
            and self.offset_bytes is None
            and self.step is None
        ):
            raise ValueError("length_bytes needs offset_bytes or step.")
        if (
            self.length_bytes is not None
            and self.step is not None
            and self.offset_bytes is None
            and "tail_bytes" in self.model_fields_set
        ):
            raise ValueError(
                "a step read takes tail_bytes (its last bytes) or length_bytes "
                "(its first bytes), not both."
            )
        return self


# --- discriminated result models (one shape per operation) ------------------

# "unread": fewer status contexts were read than the head has (OMN-20912).
_OverallState = Literal["green", "red", "pending", "unread"]


class ModelCheckContext(BaseModel):
    """One required status/check context on a PR head commit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., description="Context or check-run name.")
    state: _OverallState = Field(..., description="Normalized pass/fail/pending state.")


class ModelPrStatusResult(BaseModel):
    """Merge-readiness summary for a single PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["pr_status"] = "pr_status"
    repo: str
    pr_number: int
    overall: _OverallState = Field(
        ..., description="Rolled-up state of required checks."
    )
    blocked: bool = Field(..., description="True when the PR cannot merge right now.")
    merge_state_status: str = Field(
        ..., description="GitHub mergeStateStatus (CLEAN/BLOCKED/DIRTY/...)."
    )
    review_decision: str | None = Field(
        default=None,
        description="APPROVED / CHANGES_REQUESTED / REVIEW_REQUIRED / None.",
    )
    failing_contexts: list[str] = Field(
        default_factory=list, description="Names of required checks not passing."
    )


class ModelCiChecksResult(BaseModel):
    """Required-check rollup with per-state counts."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["ci_checks"] = "ci_checks"
    repo: str
    pr_number: int
    overall: _OverallState
    total: int = Field(..., ge=0, description="Number of required checks considered.")
    passed: int = Field(..., ge=0)
    failed: int = Field(..., ge=0)
    pending: int = Field(..., ge=0)
    failing_contexts: list[str] = Field(default_factory=list)


class ModelOpenPrSummary(BaseModel):
    """Compact summary of one open PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    title: str
    is_draft: bool
    merge_state_status: str
    review_decision: str | None = None
    head_ref: str


class ModelOpenPrsResult(BaseModel):
    """List of open PRs for a repo."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["open_prs_list"] = "open_prs_list"
    repo: str
    count: int = Field(..., ge=0)
    prs: list[ModelOpenPrSummary] = Field(default_factory=list)

    @model_validator(mode="after")
    def _count_matches_prs(self) -> ModelOpenPrsResult:
        if self.count != len(self.prs):
            raise ValueError("count must match len(prs).")
        return self


class ModelBranchProtectionResult(BaseModel):
    """Branch-protection review requirement for a repo's default branch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["branch_protection"] = "branch_protection"
    repo: str
    required_approving_review_count: int | None = Field(
        default=None,
        description="Required approving reviews, or None if unprotected.",
    )


class ModelReviewGateResult(BaseModel):
    """Review-gate state for a single PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["review_gate"] = "review_gate"
    repo: str
    pr_number: int
    review_decision: str | None = None
    unresolved_threads: int = Field(
        ..., description="Count of unresolved review threads."
    )
    blocked: bool = Field(
        ..., description="CHANGES_REQUESTED or any unresolved thread present."
    )


class ModelMergeCommitShaResult(BaseModel):
    """Merge outcome for a single PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["merge_commit_sha"] = "merge_commit_sha"
    repo: str
    pr_number: int
    merged: bool
    merge_commit_sha: str | None = None


class ModelTicketRefResult(BaseModel):
    """Linear ticket reference extracted from a PR head branch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["ticket_ref"] = "ticket_ref"
    repo: str
    pr_number: int
    head_ref: str
    ticket_id: str | None = Field(
        default=None, description="OMN-#### token found in the head branch, if any."
    )


# --- OMN-20912: Actions, PR text and release reads ---------------------------


class _ModelBoundedList(BaseModel):
    """Shared fields of a list read: GitHub's total and whether it was cut."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_count: int | None = Field(
        default=None,
        ge=0,
        description="GitHub's own total for the query, when the endpoint reports one.",
    )
    truncated: bool = Field(
        ..., description="True when more items existed than the request's limit."
    )


class ModelWorkflowRunSummary(BaseModel):
    """One workflow run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str
    workflow_id: int
    head_branch: str | None = None
    head_sha: str
    event: str
    status: str | None = None
    conclusion: str | None = None
    run_number: int
    run_attempt: int
    created_at: str
    updated_at: str
    html_url: str


class ModelWorkflowRunsResult(_ModelBoundedList):
    """Workflow runs of a repo, newest first (replaces ``gh run list``)."""

    operation: Literal["workflow_runs"] = "workflow_runs"
    repo: str
    runs: list[ModelWorkflowRunSummary] = Field(default_factory=list)

    def succeeded_at(self, head_sha: str) -> bool:
        """True when a run on ``head_sha`` concluded ``success``."""
        return any(
            run.head_sha == head_sha and run.conclusion == "success"
            for run in self.runs
        )


class ModelJobStep(BaseModel):
    """One step of a job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int
    name: str
    status: str
    conclusion: str | None = None
    started_at: str | None = None
    completed_at: str | None = None


class ModelRunJob(BaseModel):
    """One job of a workflow run, any attempt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str
    status: str
    conclusion: str | None = None
    run_attempt: int
    started_at: str | None = None
    completed_at: str | None = None
    html_url: str | None = None
    steps: list[ModelJobStep] = Field(default_factory=list)
    labels: list[str] = Field(
        default_factory=list, description="The runner labels the job asks for."
    )
    created_at: str | None = Field(
        default=None, description="When GitHub created the job, so when it queued."
    )


class ModelRunJobsResult(_ModelBoundedList):
    """Every job of one run across its attempts (replaces ``gh run view``)."""

    operation: Literal["run_jobs"] = "run_jobs"
    repo: str
    run_id: int
    jobs: list[ModelRunJob] = Field(default_factory=list)


class _ModelJobLogRead(BaseModel):
    """What one job-log read keeps; the subclasses name the operation that answered it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    job_id: int
    total_bytes: int = Field(..., ge=0, description="Length of the whole log.")
    truncated: bool = Field(
        ...,
        description="True when more of the log (or step region) lies outside the kept text.",
    )
    text: str = Field(..., description="The kept tail or window, decoded as UTF-8.")
    # OMN-17427: window and step reads. A plain tail read leaves the defaults
    # except start_offset.
    start_offset: int = Field(
        default=0, ge=0, description="Offset in the whole log of the first kept byte."
    )
    next_offset: int | None = Field(
        default=None,
        ge=0,
        description="offset_bytes of the next window; None when the region ended.",
    )
    read_ceiling_hit: bool = Field(
        default=False, description="The read stopped at the transport's byte ceiling."
    )
    step_name: str | None = None
    step_number: int | None = None
    step_status: str | None = None
    step_conclusion: str | None = None
    step_started_at: str | None = None
    step_completed_at: str | None = None
    region_start: int | None = Field(
        default=None, ge=0, description="Offset in the whole log where the step begins."
    )
    region_end: int | None = Field(
        default=None, ge=0, description="Offset in the whole log where the step ends."
    )
    region_bounds: Literal["timestamp"] | None = Field(
        default=None, description="How the step's region was found."
    )


class ModelJobLogTailResult(_ModelJobLogRead):
    """The end of one job's log, at most the request's tail_bytes."""

    operation: Literal["job_log_tail"] = "job_log_tail"


class ModelJobLogFillResult(_ModelJobLogRead):
    """One named job's log, served from the cache or downloaded into it on a miss (OMN-23308)."""

    operation: Literal["job_log_fill"] = "job_log_fill"


class EnumArtifactFetchRefusal(StrEnum):
    """Why an artifact archive was not fetched."""

    OVER_SIZE_CAP = "over_size_cap"
    EXPIRED = "expired"
    NOT_IN_RUN = "not_in_run"


class ModelArtifactSummary(BaseModel):
    """One artifact of a workflow run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str
    size_in_bytes: int = Field(..., ge=0)
    expired: bool
    digest: str | None = None
    created_at: str | None = None
    expires_at: str | None = None


class ModelArtifactContent(BaseModel):
    """One artifact's archive (a zip), fetched under the size cap."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    artifact_id: int
    name: str
    size_bytes: int = Field(..., ge=0)
    sha256: str = Field(..., pattern=r"^[0-9a-f]{64}$")
    content_base64: str


class ModelArtifactsResult(_ModelBoundedList):
    """Artifacts of one run, and one bounded archive when asked (``gh run download``)."""

    operation: Literal["artifacts"] = "artifacts"
    repo: str
    run_id: int
    artifacts: list[ModelArtifactSummary] = Field(default_factory=list)
    fetched: ModelArtifactContent | None = None
    fetch_refused: EnumArtifactFetchRefusal | None = Field(
        default=None,
        description="Set when an artifact_id was asked for and not fetched.",
    )

    @model_validator(mode="after")
    def _fetched_or_refused(self) -> ModelArtifactsResult:
        if self.fetched is not None and self.fetch_refused is not None:
            raise ValueError("an artifact is either fetched or refused, not both.")
        return self


class ModelPrComment(BaseModel):
    """One conversation comment on a PR."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    author: str
    created_at: str
    updated_at: str
    body: str
    body_truncated: bool


class ModelPrTextResult(_ModelBoundedList):
    """A PR's title, body and conversation comments (``gh pr view --comments``).

    ``total_count`` and ``truncated`` describe the comments.
    """

    operation: Literal["pr_text"] = "pr_text"
    repo: str
    pr_number: int
    title: str
    body: str
    body_truncated: bool
    state: str
    is_draft: bool
    merged: bool
    author: str
    head_ref: str
    head_sha: str
    base_ref: str
    head_repo: str | None = None
    # True when the head branch lives in another repository than ``repo``
    # (a fork), and also when the head repository is gone. None: an older
    # node that did not report it; a caller that must refuse forks treats
    # None as unknown, never as same-repository.
    is_cross_repository: bool | None = None
    comments: list[ModelPrComment] = Field(default_factory=list)


class ModelRelease(BaseModel):
    """One release."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    tag_name: str
    name: str | None = None
    draft: bool
    prerelease: bool
    target_commitish: str
    created_at: str
    published_at: str | None = None
    html_url: str


class ModelTag(BaseModel):
    """One tag and the commit it points at."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    sha: str


class ModelReleasesResult(BaseModel):
    """Releases and tags of a repo, newest first (``gh release list``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["releases"] = "releases"
    repo: str
    releases: list[ModelRelease] = Field(default_factory=list)
    releases_truncated: bool
    tags: list[ModelTag] = Field(default_factory=list)
    tags_truncated: bool


class ModelPrHead(BaseModel):
    """One PR's head commit and merge outcome (OMN-20977).

    ``state`` is MERGED, OPEN or CLOSED when the source can tell them apart.
    UNMERGED is a PR the canonical clone shows was not merged into a base it
    scanned; a clone cannot tell an open PR from a closed one.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int = Field(..., gt=0)
    state: Literal["MERGED", "OPEN", "CLOSED", "UNMERGED"]
    head_oid: str = Field(..., pattern=r"^[0-9a-f]{40}$")
    head_ref: str | None = Field(
        default=None, description="The head branch, when the source names it."
    )
    base_ref: str | None = None
    merge_commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}$")
    merged_at: str | None = None


class ModelPrHeadsResult(_ModelBoundedList):
    """Every PR's head commit and merge outcome, newest first (OMN-20977).

    Replaces ``gh pr list --state merged|open --json headRefName,headRefOid``.
    The ``branch`` and ``head_sha`` request fields narrow the list.
    """

    operation: Literal["pr_heads"] = "pr_heads"
    repo: str
    prs: list[ModelPrHead] = Field(default_factory=list)


# --- OMN-21146: commit checks and PR merge details ---------------------------


class ModelCheckRun(BaseModel):
    """One check run on a commit, including its app and check-suite branch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str
    app_slug: str | None = None
    status: str
    conclusion: str | None = None
    head_branch: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    #: The check run's output summary, only when the request set ``include_output``.
    output_summary: str | None = Field(default=None, max_length=MAX_TEXT_CHARS)

    @model_serializer(mode="wrap")
    def _omit_an_unset_summary(
        self, handler: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        """An answer that carries no summary has the shape it had before the field existed, so an older consumer decodes it."""
        dumped = dict(handler(self))
        if dumped.get("output_summary") is None:
            dumped.pop("output_summary", None)
        return dumped


class ModelCommitCheckRunsResult(_ModelBoundedList):
    """Commit check runs (replaces ``gh api repos/<r>/commits/<sha>/check-runs``)."""

    operation: Literal["commit_check_runs"] = "commit_check_runs"
    repo: str
    head_sha: str
    check_name: str | None = None
    check_runs: list[ModelCheckRun] = Field(default_factory=list)


class ModelCommitStatus(BaseModel):
    """One commit status posted on a commit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    context: str
    state: str
    target_url: str | None = None
    description: str | None = None
    created_at: str | None = None


class ModelCommitStatusesResult(_ModelBoundedList):
    """The statuses posted on a commit, newest first (replaces ``gh api repos/<r>/commits/<sha>/statuses``)."""

    operation: Literal["commit_statuses"] = "commit_statuses"
    repo: str
    head_sha: str
    statuses: list[ModelCommitStatus] = Field(default_factory=list)


class ModelCodeScanningAlert(BaseModel):
    """One open code-scanning alert: its rule, severity and the place it was found."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int = Field(..., gt=0)
    rule_id: str
    severity: str | None = None
    security_severity: str | None = None
    path: str | None = None
    line: int | None = None
    html_url: str | None = None


class ModelCodeScanningAlertsResult(_ModelBoundedList):
    """The open code-scanning alerts of one ref (replaces ``gh api .../code-scanning/alerts``).

    A repository with no analysis for the ref, with scanning off, or whose token
    cannot read alerts is an ``available=False`` answer that names the reason; it
    is not an error and it carries no alerts. Any other failed GitHub answer, or
    no answer, is an ``available=False`` answer with reason ``transport_failure``.
    """

    operation: Literal["code_scanning_alerts"] = "code_scanning_alerts"
    repo: str
    ref: str
    available: bool
    unavailable_reason: (
        Literal["no_analysis", "not_enabled", "forbidden", "transport_failure"] | None
    ) = None
    alerts: list[ModelCodeScanningAlert] = Field(default_factory=list)

    @model_validator(mode="after")
    def _reason_matches_availability(self) -> ModelCodeScanningAlertsResult:
        if self.available and self.unavailable_reason is not None:
            raise ValueError("an available answer carries no unavailable_reason.")
        if not self.available and self.unavailable_reason is None:
            raise ValueError("an unavailable answer names its unavailable_reason.")
        if not self.available and self.alerts:
            raise ValueError("an unavailable answer carries no alerts.")
        return self


class ModelRepoFileResult(BaseModel):
    """One file's text at one commit, read through the contents API."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["repo_file"] = "repo_file"
    repo: str
    head_sha: str
    file_path: str
    found: bool
    text: str | None = None

    @model_validator(mode="after")
    def _found_matches_text(self) -> ModelRepoFileResult:
        if self.found and self.text is None:
            raise ValueError("a found repo_file result must carry its text.")
        if not self.found and self.text is not None:
            raise ValueError("a missing repo_file result must not carry text.")
        return self


class ModelMergedPrResult(BaseModel):
    """PR state, head refs and merge details (replaces ``gh pr view --json``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["merged_pr"] = "merged_pr"
    repo: str
    pr_number: int
    state: str
    merged: bool
    head_sha: str
    head_ref: str
    base_ref: str
    merge_commit_sha: str | None = None
    merged_at: str | None = None


class ModelPrReviewThreadComment(BaseModel):
    """One comment of a review thread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    comment_id: int
    author: str
    created_at: str
    url: str
    body: str
    body_truncated: bool


class ModelPrReviewThread(BaseModel):
    """One review thread: where it sits, whether it is resolved, its comments.

    ``root_comment_id`` is the id of the thread's first comment, the id a reply
    to the thread names.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    thread_id: str
    is_resolved: bool
    is_outdated: bool
    path: str | None = None
    line: int | None = None
    root_comment_id: int
    comment_count: int = Field(
        ..., ge=0, description="GitHub's count; comments holds the first of them."
    )
    comments: list[ModelPrReviewThreadComment] = Field(default_factory=list)


class ModelPrReviewThreadsResult(_ModelBoundedList):
    """A PR's review threads, oldest first, with resolved state (GraphQL).

    ``total_count`` and ``truncated`` describe the threads.
    """

    operation: Literal["pr_review_threads"] = "pr_review_threads"
    repo: str
    pr_number: int
    threads: list[ModelPrReviewThread] = Field(default_factory=list)


class ModelOpenPrFact(BaseModel):
    """What the duplicate-fix guard folds over for one open PR (OMN-22654).

    ``fix_markers`` are the PR body's ``Fix-Check:`` and ``Fix-Cause:`` lines,
    whole and in body order, so the body itself never travels on the bus.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int = Field(..., gt=0)
    head_ref: str = Field(..., min_length=1)
    head_sha: str = Field(..., pattern=r"^[0-9a-f]{40}$")
    base_ref: str = Field(..., min_length=1)
    title: str
    draft: bool
    fix_markers: list[str] = Field(default_factory=list)


class ModelOpenPrFactsResult(_ModelBoundedList):
    """Every open PR of a repo with the facts the duplicate-fix guard needs, newest first.

    Replaces the PR watcher's open records for a caller that has no watcher
    state. ``total_count`` and ``truncated`` describe the open PRs: a caller
    that must see every one refuses a truncated answer.
    """

    operation: Literal["open_pr_facts"] = "open_pr_facts"
    repo: str
    prs: list[ModelOpenPrFact] = Field(default_factory=list)


class ModelPrHeadFactsResult(BaseModel):
    """A PR's head commit, author, labels and title (OMN-21146)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["pr_head_facts"] = "pr_head_facts"
    repo: str
    pr_number: int
    head_sha: str
    author: str = ""
    labels: list[str] = Field(default_factory=list)
    title: str = ""


class ModelPrFile(BaseModel):
    """One file a PR changed, with GitHub's change status (OMN-21146)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    filename: str
    status: str


class ModelPrFilesResult(_ModelBoundedList):
    """The files a PR changed; a cut list says so."""

    operation: Literal["pr_files"] = "pr_files"
    repo: str
    pr_number: int
    files: list[ModelPrFile] = Field(default_factory=list)


class ModelCommitParentsResult(BaseModel):
    """The parent commits of one commit (OMN-21146)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["commit_parents"] = "commit_parents"
    repo: str
    head_sha: str
    parents: list[str] = Field(default_factory=list)


class ModelMergedPrCandidate(BaseModel):
    """One merged PR a ticket search matched (OMN-21146)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int = Field(..., gt=0)
    title: str
    head_ref: str


class ModelMergedPrSearchResult(_ModelBoundedList):
    """Merged PRs GitHub's search matches for a ticket id.

    The match is GitHub's full-text one; a caller keeps only the exact tokens.
    """

    operation: Literal["merged_pr_search"] = "merged_pr_search"
    repo: str
    ticket_id: str
    prs: list[ModelMergedPrCandidate] = Field(default_factory=list)


class ModelRequiredContextsResult(BaseModel):
    """A branch's required check names from classic protection and rulesets.

    Each source is read on its own. A source that could not be read has ``None``
    names and the failure text in its detail, so a caller tells a deleted or
    unprotected branch from a refused credential.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["required_contexts"] = "required_contexts"
    repo: str
    branch: str
    classic_contexts: list[str] | None = None
    classic_detail: str = ""
    rule_contexts: list[str] | None = None
    rules_detail: str = ""


class ModelRollupCheckRun(BaseModel):
    """One latest check run with its check suite."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    name: str
    status: str
    conclusion: str | None = None
    completed_at: str | None = None
    suite_id: int | None = None


class ModelCheckSuiteBranch(BaseModel):
    """One check suite and the branch it ran for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: int
    head_branch: str | None = None


class ModelCommitCheckRollupResult(_ModelBoundedList):
    """A commit's latest check runs and its check suites' branches (OMN-21146).

    ``truncated`` is true when either list was cut; a caller refuses that.
    """

    operation: Literal["commit_check_rollup"] = "commit_check_rollup"
    repo: str
    head_sha: str
    check_runs: list[ModelRollupCheckRun] = Field(default_factory=list)
    check_suites: list[ModelCheckSuiteBranch] = Field(default_factory=list)


class ModelCheckRunAnnotationsResult(_ModelBoundedList):
    """The annotation messages of one check run (OMN-21146)."""

    operation: Literal["check_run_annotations"] = "check_run_annotations"
    repo: str
    check_run_id: int
    messages: list[str] = Field(default_factory=list)


class ModelNotFoundResult(BaseModel):
    """The read's subject does not exist: GitHub answered HTTP 404 (OMN-27042).

    An expected answer (a job log not cached, a run that is gone, a workflow that does
    not exist), terminalized on read-completed like any other result. The gateway raises
    only for transport failures and 5xx.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["not_found"] = "not_found"
    outcome: Literal["not_found"] = "not_found"
    http_status: int = Field(..., description="The HTTP status GitHub answered (404).")
    requested_operation: str = Field(
        ..., description="The gateway operation whose read found nothing."
    )
    repo: str
    name: str = Field(
        ...,
        description="What was not found: the workflow name, or the run or job log named by id.",
    )
    detail: str = Field(default="", description="The failure text, for a reader.")


class ModelRateLimitedResult(BaseModel):
    """GitHub refused the read for quota: HTTP 429, or 403 with no calls left (OMN-26674).

    An expected answer, terminalized like any other result so a caller backs off for
    ``retry_after_seconds`` instead of reading a fault. A plain 403 and a 5xx still raise.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["rate_limited"] = "rate_limited"
    outcome: Literal["rate_limited"] = "rate_limited"
    http_status: int = Field(..., description="The HTTP status GitHub answered.")
    requested_operation: str = Field(
        ..., description="The gateway operation the quota refused."
    )
    repo: str
    retry_after_seconds: int | None = Field(
        default=None, description="GitHub's retry-after header, when it sent one."
    )
    remaining: int | None = Field(
        default=None, description="GitHub's x-ratelimit-remaining header, when sent."
    )
    detail: str = Field(default="", description="The failure text, for a reader.")


GithubGatewayResult = Annotated[
    ModelPrStatusResult
    | ModelCiChecksResult
    | ModelOpenPrsResult
    | ModelBranchProtectionResult
    | ModelReviewGateResult
    | ModelMergeCommitShaResult
    | ModelTicketRefResult
    | ModelWorkflowRunsResult
    | ModelRunJobsResult
    | ModelJobLogTailResult
    | ModelJobLogFillResult
    | ModelArtifactsResult
    | ModelPrTextResult
    | ModelReleasesResult
    | ModelPrHeadsResult
    | ModelCommitCheckRunsResult
    | ModelCommitStatusesResult
    | ModelMergedPrResult
    | ModelRepoFileResult
    | ModelCodeScanningAlertsResult
    | ModelPrReviewThreadsResult
    | ModelOpenPrFactsResult
    | ModelPrHeadFactsResult
    | ModelPrFilesResult
    | ModelCommitParentsResult
    | ModelMergedPrSearchResult
    | ModelRequiredContextsResult
    | ModelCommitCheckRollupResult
    | ModelCheckRunAnnotationsResult
    | ModelNotFoundResult
    | ModelRateLimitedResult,
    Field(discriminator="operation"),
]


class ModelGithubGatewayResponse(BaseModel):
    """Runtime event wrapper carrying the discriminated result.

    The CLI prints the inner ``result`` directly (the small typed object); the
    runtime effect handler emits this wrapper as its terminal event.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    result: GithubGatewayResult


def require_found(result: GithubGatewayResult) -> GithubGatewayResult:
    """Return the result, or raise GatewayNotFoundError for a not_found answer (OMN-27042)."""
    if isinstance(result, ModelNotFoundResult):
        raise GatewayNotFoundError(
            f"gateway {result.requested_operation}: {result.detail}",
            http_status=result.http_status,
        )
    return result


__all__: list[str] = [
    "DEFAULT_ARTIFACT_MAX_BYTES",
    "DEFAULT_LIST_LIMIT",
    "DEFAULT_LOG_TAIL_BYTES",
    "MAX_ARTIFACT_MAX_BYTES",
    "MAX_LIST_LIMIT",
    "MAX_LOG_TAIL_BYTES",
    "MAX_TEXT_CHARS",
    "EnumArtifactFetchRefusal",
    "EnumGithubGatewayOperation",
    "GithubGatewayResult",
    "ModelArtifactContent",
    "ModelArtifactSummary",
    "ModelArtifactsResult",
    "ModelBranchProtectionResult",
    "ModelCheckContext",
    "ModelCheckRun",
    "ModelCheckRunAnnotationsResult",
    "ModelCheckSuiteBranch",
    "ModelCiChecksResult",
    "ModelCodeScanningAlert",
    "ModelCodeScanningAlertsResult",
    "ModelCommitCheckRollupResult",
    "ModelCommitCheckRunsResult",
    "ModelCommitParentsResult",
    "ModelCommitStatus",
    "ModelCommitStatusesResult",
    "ModelGithubGatewayRequest",
    "ModelGithubGatewayResponse",
    "ModelJobLogFillResult",
    "ModelJobLogTailResult",
    "ModelJobStep",
    "ModelMergeCommitShaResult",
    "ModelMergedPrCandidate",
    "ModelMergedPrResult",
    "ModelMergedPrSearchResult",
    "ModelNotFoundResult",
    "ModelOpenPrFact",
    "ModelOpenPrFactsResult",
    "ModelOpenPrSummary",
    "ModelOpenPrsResult",
    "ModelPrComment",
    "ModelPrFile",
    "ModelPrFilesResult",
    "ModelPrHead",
    "ModelPrHeadFactsResult",
    "ModelPrHeadsResult",
    "ModelPrReviewThread",
    "ModelPrReviewThreadComment",
    "ModelPrReviewThreadsResult",
    "ModelPrStatusResult",
    "ModelPrTextResult",
    "ModelRateLimitedResult",
    "ModelRelease",
    "ModelReleasesResult",
    "ModelRepoFileResult",
    "ModelRequiredContextsResult",
    "ModelReviewGateResult",
    "ModelRollupCheckRun",
    "ModelRunJob",
    "ModelRunJobsResult",
    "ModelTag",
    "ModelTicketRefResult",
    "ModelWorkflowRunSummary",
    "ModelWorkflowRunsResult",
    "require_found",
]
