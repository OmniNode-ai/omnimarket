# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and port models of the lane push node (OMN-26666).

The request has no field that holds a credential and forbids extra fields, so a
lane cannot hand one in, and cannot ask for a force push either.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    StrictStr,
    TypeAdapter,
    field_serializer,
    field_validator,
)
from pydantic_core import to_json

from omnimarket.models.model_delegated_code_edit import (
    ModelCheckResult,
    ModelCodeEditResult,
    ModelDelegatedCodeEditRequest,
)

# The remote head of a branch that does not exist yet.
NULL_HEAD: Final[str] = "0" * 40

_SHA = r"^[0-9a-f]{40}$"
_REPOSITORY = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$"
_BRANCH = r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}$"


class EnumLanePushOutcome(StrEnum):
    PUSHED = "pushed"
    REFUSED = "refused"
    MOVED = "moved"


class EnumLanePushRefusal(StrEnum):
    NOT_A_TEST_REPOSITORY = "not_a_test_repository"
    PROTECTED_BRANCH = "protected_branch"
    CHECK_FAILED = "check_failed"
    PUSH_REJECTED = "push_rejected"


class ModelLanePushSource(BaseModel):
    """Where the commits are: a bundle the lane stored, or a ref it stored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["bundle", "stored_ref"]
    location: str = Field(min_length=1)
    head_sha: str = Field(pattern=_SHA)


class ModelLanePushRequest(BaseModel):
    """One lane's hand-over for one branch."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    correlation_id: UUID
    lane: str = Field(min_length=1)
    repository: str = Field(pattern=_REPOSITORY)
    branch: str = Field(pattern=_BRANCH)
    expected_remote_head: str = Field(pattern=_SHA)
    source: ModelLanePushSource


class ModelLanePushCheckVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    passed: bool
    finding: str = ""


class ModelLanePushAttempt(BaseModel):
    """What the pusher saw: its exit code and the remote head it read back."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    exit_code: int
    remote_head_after: str


class ModelLaneRulingState(BaseModel):
    """The lane's claim and its rulings as read from the bus."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    claim_found: bool
    unacknowledged_rulings: tuple[str, ...] = ()


class ModelLanePushResult(BaseModel):
    """The one answer: pushed, refused with the reason, or moved."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    outcome: EnumLanePushOutcome
    correlation_id: UUID
    repository: str
    branch: str
    remote_head: str | None = None
    refusal: EnumLanePushRefusal | None = None
    refused_check: str | None = None
    reason: str | None = None
    # A result carrying a cause is published by the runtime on the contract's failure
    # terminal (lane-push-failed); the handler leaves it None for pushed/refused/moved.
    terminal_failure_cause: str | None = None


class _PrepareTarget(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    repository: str = Field(pattern=_REPOSITORY)
    base_branch: str = Field(pattern=_BRANCH)
    base_sha: str = Field(pattern=_SHA)
    branch: str = Field(pattern=_BRANCH)


class ModelLanePrepareJob(_PrepareTarget):
    """Pins and limits supplied by the assigning side, independently of the receipt."""

    loop_run_id: str = Field(pattern=r"\S")
    correlation_id: str = Field(pattern=r"\S")
    diff_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    diff_bytes: int = Field(ge=0)
    # Same outer bounds as a lab code draft and its work unit. No default budget.
    max_diff_bytes: int = Field(ge=1, le=5_000_000)
    timeout_seconds: int = Field(ge=1, le=7200)
    expected_tree: str | None = Field(default=None, pattern=_SHA)


class ModelLanePrepareResume(BaseModel):
    """The resume block's independent copy of the diff identity."""

    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)

    diff_sha256: str
    resumable: bool


_CHECKS = TypeAdapter(tuple[ModelCheckResult, ...])


class ModelLanePrepareReceipt(BaseModel):
    """Project the v2 request and evidence, omitting turn and resume histories."""

    model_config = ConfigDict(extra="ignore", frozen=True, serialize_by_alias=True)

    schema_version: Literal["delegated-code-edit-loop-receipt.v2"] = Field(
        alias="schema"
    )
    loop_run_id: str = Field(strict=True, pattern=r"\S")
    correlation_id: str = Field(strict=True, pattern=r"\S")
    diff: StrictStr = Field(repr=False)
    diff_truncated: StrictBool = False
    result: ModelCodeEditResult
    request: ModelDelegatedCodeEditRequest = Field(repr=False)
    delegate_run_ids: tuple[StrictStr, ...]
    checks: tuple[ModelCheckResult, ...]
    resume: ModelLanePrepareResume
    error: dict[str, object] | None = Field(repr=False)

    # Strict JSON validation permits wire arrays and enum values, but never
    # silently turns a boolean into a passing exit code or a turn count.
    @field_validator("result", mode="before")
    @classmethod
    def _result(cls, value: object) -> ModelCodeEditResult:
        return ModelCodeEditResult.model_validate_json(to_json(value), strict=True)

    @field_validator("request", mode="before")
    @classmethod
    def _request(cls, value: object) -> ModelDelegatedCodeEditRequest:
        return ModelDelegatedCodeEditRequest.model_validate_json(
            to_json(value), strict=True
        )

    @field_validator("checks", mode="before")
    @classmethod
    def _checks(cls, value: object) -> tuple[ModelCheckResult, ...]:
        return _CHECKS.validate_json(to_json(value), strict=True)


class ModelLanePrepareRequest(_PrepareTarget):
    """An offline request. The caller cannot supply its own job or checkout."""

    receipt: ModelLanePrepareReceipt


class ModelLanePrepareResult(BaseModel):
    """The prepared tree and its exact path set. No patch content or command output."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    prepared: StrictBool
    reason: StrictStr
    tree_sha: str | None = Field(default=None, strict=True, pattern=_SHA)
    changed_paths: tuple[StrictStr, ...] = ()


class ModelLaneCommitRequest(BaseModel):
    """Only the edit and message come over the wire. The runtime supplies the job."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    edit: ModelLanePrepareRequest
    message: StrictStr = Field(min_length=1, repr=False)

    @field_serializer("edit", mode="wrap")
    def _keep_missing_evidence(
        self, edit: ModelLanePrepareRequest, serialize: SerializerFunctionWrapHandler
    ) -> dict[str, object]:
        """Serializing an incomplete capture must never certify it as uncut."""
        data: dict[str, object] = serialize(edit)
        receipt = data.get("receipt")
        if (
            isinstance(receipt, dict)
            and "diff_truncated" not in edit.receipt.model_fields_set
        ):
            receipt.pop("diff_truncated", None)
        return data


class ModelLaneCommitResult(BaseModel):
    """Return the object id only after checking the final Git objects and workspace."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)
    reason: StrictStr
    commit_sha: str | None = Field(default=None, pattern=_SHA)


__all__ = [
    "NULL_HEAD",
    "EnumLanePushOutcome",
    "EnumLanePushRefusal",
    "ModelLaneCommitRequest",
    "ModelLaneCommitResult",
    "ModelLanePrepareJob",
    "ModelLanePrepareReceipt",
    "ModelLanePrepareRequest",
    "ModelLanePrepareResult",
    "ModelLanePrepareResume",
    "ModelLanePushAttempt",
    "ModelLanePushCheckVerdict",
    "ModelLanePushRequest",
    "ModelLanePushResult",
    "ModelLanePushSource",
    "ModelLaneRulingState",
]
