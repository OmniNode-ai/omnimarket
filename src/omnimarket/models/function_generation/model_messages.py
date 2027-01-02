# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Commands, events and the stored state of one generation run (OMN-28423).

A verdict is "wrong" when tests judged an answer and "unserved" when a call ended without one; the two are never
merged. Every event names the contract by its hash, so an answer to an older contract is dropped.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from omnibase_core.models.delegation.wire.model_delegation_completed import (
    ModelDelegationCompleted,
)
from omnibase_core.models.delegation.wire.model_delegation_failed import (
    ModelDelegationFailed,
)
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from omnimarket.models.delegation.wire.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.models.function_generation.model_contract import (
    TYPE_CHECK,
    ModelDoneCheck,
    ModelGenerationContract,
)
from omnimarket.models.overlay_documents.model_function_generation_overlay import (
    ModelFunctionGenerationOverlay,
    ModelFunctionGenerationRunLimits,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

#: The form of the stored run state this code writes and trusts. A row without it is never read as current.
STATE_VERSION = 2

#: The hex digits of a run id that key its row. Every call id of the run starts with them,
#: so a model's reply, which carries only its own call id, names the row of its run.
_KEY_DIGITS = 24


def job_key_of(identifier: UUID) -> str:
    """The row key of the run a run id or a call id belongs to."""
    return identifier.hex[:_KEY_DIGITS]


def call_id(run_id: UUID, seed: str) -> UUID:
    """A call id of the run: the run's key digits, then a part that differs per call."""
    return UUID(hex=job_key_of(run_id) + uuid5(run_id, seed).hex[_KEY_DIGITS:])


class EnumGenerationLevel(StrEnum):
    FUNCTION = "function"
    PART = "part"
    WORKFLOW = "workflow"


class EnumRunOutcome(StrEnum):
    TESTS_PASSED = "tests_passed"
    UNFINISHED = "unfinished"
    STUCK = "stuck"
    UNASSIGNED = "unassigned"
    UNSERVED = "unserved"
    REFUSED = "refused"


class EnumRunPhase(StrEnum):
    """Where a stored run stands; written out, and checked before anything is sent."""

    CHECKING = "checking"
    READING = "reading_earlier_run"
    VALIDATING = "validating_carried_bodies"
    BUILDING = "building"
    CLOSED = "closed"


class EnumWholeAttempt(StrEnum):
    """The one attempt at a whole part: whether it was used, and whether it changed the run."""

    NOT_USED = "not_used"
    PENDING = "pending"
    CHANGED = "changed"
    REJECTED = "rejected"


class EnumGateStatus(StrEnum):
    OPEN = "open"
    PASSED = "passed"


class ModelGenerationRunRequest(BaseModel):
    """The run command."""

    model_config = _FROZEN

    correlation_id: UUID
    emitted_at: datetime
    contract: ModelGenerationContract
    continues_run_id: UUID | None = None
    token_budget: int | None = Field(default=None, ge=0, strict=True)
    frame_source: str = Field(
        default="",
        description="The committed frame whose sha256 the contract pins.",
    )


class EnumCheckFailure(StrEnum):
    """How a check did not pass. Only a failed assertion of that check proves it."""

    NONE = ""
    ASSERTION = "assertion"
    ERROR = "error"
    TIMEOUT = "timeout"
    NOT_RUN = "not_run"


def check_mark(check_id: str) -> str:
    """What the assertions the program writes for one check say, and nothing else does."""
    return f"[check {check_id}]"


def failure_of(message: str, check_id: str) -> EnumCheckFailure:
    """The kind of a failed case: its own assertion, or anything else."""
    if check_mark(check_id) in message:
        return EnumCheckFailure.ASSERTION
    return EnumCheckFailure.ERROR


class ModelObservedValue(BaseModel):
    """One live value as the failed case saw it: the name of its type and its repr."""

    model_config = _FROZEN

    type: str
    value: str


class ModelObservedArgument(BaseModel):
    """One argument of the failing call, as the live object the call received."""

    model_config = _FROZEN

    name: str
    type: str
    value: str


class ModelCaseObservation(BaseModel):
    """What one failed case had live, recorded before any message text was written."""

    model_config = _FROZEN

    case: str
    arguments: tuple[ModelObservedArgument, ...]
    expected: ModelObservedValue | None = None
    received: ModelObservedValue | None = None
    error_class: str


class ModelCheckResult(BaseModel):
    model_config = _FROZEN

    check_id: str
    passed: bool
    error: str = ""
    failure: EnumCheckFailure = EnumCheckFailure.NONE
    detail: str = Field(
        default="",
        description="What a passing test reported, such as a record's fields.",
    )
    observation: ModelCaseObservation | None = Field(
        default=None,
        description="What a failed case had live, as its test recorded it.",
    )
    observation_missing: str = Field(
        default="",
        description="Why a failed case has no typed observation.",
    )


class ModelTestRunRequest(BaseModel):
    """Run one level's test file against one module."""

    model_config = _FROZEN

    correlation_id: UUID
    run_id: UUID
    contract_hash: str
    level: EnumGenerationLevel
    item: str
    module_source: str
    test_source: str
    check_ids: tuple[str, ...]
    joined_source: str = Field(
        default="",
        description="The joined present code, for tests sent down from a higher level.",
    )
    type_modules: tuple[str, ...] = Field(
        default=(),
        description="Defining modules to pin even before a body needs their names.",
    )
    type_sources: tuple[str, ...] = Field(
        default=(),
        description="The sources the strict type check reads; with them check_ids holds it once.",
    )

    def digest(self) -> str:
        """Over the whole request: ids, level, module, sources, tests and ordered obligations."""
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()


def sources_digest(sources: tuple[str, ...]) -> str:
    return hashlib.sha256(json.dumps(sources).encode("utf-8")).hexdigest()


class ModelTypeIdentity(BaseModel):
    """What one type verdict judged and with what: the sources, the settings and the tool."""

    model_config = _FROZEN

    sources: str = Field(min_length=1)
    settings: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    modules: str = Field(
        default="", description="The digest of the files of the imported modules."
    )


class ModelGenerationRunKeyed(BaseModel):
    """A message of one run, keyed to that run's row. Each subclass declares ``run_id``."""

    if TYPE_CHECKING:
        run_id: UUID

    @property
    def job_key(self) -> str:
        return job_key_of(self.run_id)


class ModelTestRunCompleted(ModelGenerationRunKeyed):
    """The runner's verdict; ``unrun`` says the tests never ran."""

    model_config = _FROZEN

    correlation_id: UUID
    run_id: UUID
    contract_hash: str
    results: tuple[ModelCheckResult, ...] = ()
    unrun: str = ""
    request_digest: str = Field(
        default="",
        description="The digest of the request the runner executed, computed by the runner.",
    )


class ModelGenerationTaskRequested(BaseModel):
    """Event: one function was asked of a model."""

    model_config = _FROZEN

    run_id: UUID
    contract_hash: str
    part: str
    function: str
    task_correlation_id: UUID
    failing_check: str = ""


class ModelGenerationVerdict(BaseModel):
    """Event: one test verdict, or one call that ended without an answer."""

    model_config = _FROZEN

    run_id: UUID
    contract_hash: str
    level: EnumGenerationLevel
    item: str
    passed: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    kept: bool = False
    tries: int = 0
    unserved: str = ""


class ModelGenerationEnded(BaseModel):
    """Event: the run closed."""

    model_config = _FROZEN

    run_id: UUID
    contract_hash: str
    outcome: EnumRunOutcome
    continues_run_id: UUID | None = None
    token_budget: int | None = Field(default=None, ge=0, strict=True)
    kept_functions: tuple[str, ...] = ()
    ready_functions: tuple[str, ...] = ()
    total_tokens_in: int = 0
    total_tokens_out: int = 0
    calls_without_usage: int = 0
    tokens_at_least: bool = False
    level: EnumGenerationLevel | None = None
    item: str = ""
    function: str = ""
    test: str = ""
    error: str = ""
    module_source: str = ""
    artifact_digest: str = ""
    check_revision: str = ""
    child_obligations: tuple[str, ...] = ()
    unproven_checks: tuple[str, ...] = Field(
        default=(),
        description="Checks no wrong version was put to; each is judged by its own verdict.",
    )
    tries: int = Field(default=0, description="Model answers received in the run.")
    tokens_in: int = 0
    tokens_out: int = 0
    added_imports: tuple[str, ...] = ()
    whole_attempt: EnumWholeAttempt = EnumWholeAttempt.NOT_USED


class ModelRuntimeVerdict(BaseModel):
    """What a runtime found when it ran one artifact: a record of its own, never part of the run's end."""

    model_config = _FROZEN

    run_id: UUID
    artifact_digest: str
    contract_digest: str
    check_revision: str
    child_obligations: tuple[str, ...]
    passed: bool


def run_reading(
    ended: ModelGenerationEnded, verdicts: Iterable[ModelRuntimeVerdict]
) -> str:
    """What an ended run reads as. "works" is only ever this join; no record stores it."""
    if ended.outcome is EnumRunOutcome.TESTS_PASSED:
        for verdict in verdicts:
            if (
                verdict.passed
                and verdict.run_id == ended.run_id
                and verdict.artifact_digest == ended.artifact_digest
                and verdict.contract_digest == ended.contract_hash
                and verdict.check_revision == ended.check_revision
                and set(verdict.child_obligations) == set(ended.child_obligations)
            ):
                return "works"
    return ended.outcome.value


class ModelFailedAnswer(BaseModel):
    """An answer that did not help, with the error it led to."""

    model_config = _FROZEN

    body: str
    error: str
    check_id: str = Field(default="", description="The check the error is of.")


class ModelCheckRow(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_id: str
    text: str


class ModelRequestIds(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    check_ids: tuple[str, ...]


class ModelGateState(BaseModel):
    """The progress of one judged item: a function, a part or the workflow."""

    model_config = _FROZEN

    level: EnumGenerationLevel
    item: str
    status: EnumGateStatus = EnumGateStatus.OPEN
    passing: frozenset[str] = frozenset()
    seen: frozenset[frozenset[str]] = frozenset()
    tries: int = 0
    asked: dict[str, int] = Field(default_factory=dict)
    failed_answers: tuple[ModelFailedAnswer, ...] = ()
    errors: dict[str, str] = Field(default_factory=dict)
    history: tuple[str, ...] = Field(
        default=(),
        description="The checks asked and failed; equal verdicts that follow each other count once.",
    )
    blames: dict[str, str] = Field(
        default_factory=dict, description="What each failed level check recorded."
    )


class ModelRepairRecord(BaseModel):
    """The last failed check of one function and what was asked about it, stored before it is asked.

    The model is the one whose answer led to the question; the settings are those the loop sends it with.
    """

    model_config = _FROZEN

    check_id: str = ""
    input_digest: str = ""
    context_digest: str = ""
    answer_digest: str = ""
    question_digest: str = ""
    model: str = ""
    settings: str = ""
    answer: str = Field(default="", description="The last rejected answer.")
    answer_context: str = Field(
        default="", description="The context the answer was last judged in."
    )
    refused: str = Field(
        default="", description="Why the last answer was refused for its form."
    )
    asked: dict[str, int] = Field(
        default_factory=dict, description="Questions sent, by the digest of a failure."
    )
    observed: dict[str, str] = Field(
        default_factory=dict,
        description="Typed observations, by the digest of the error text.",
    )


class ModelPendingCall(BaseModel):
    """A command sent and not yet answered."""

    model_config = _FROZEN

    function: str = ""
    gate: str
    asked_check: str = ""
    delegation: ModelDelegationRequest | None = None
    test_run: ModelTestRunRequest | None = None
    unserved_calls: int = 0
    proof: bool = False
    confirm: bool = Field(
        default=False,
        description="The wrong body run beside a passing answer, to prove its checks.",
    )
    baseline: bool = False
    version: int = Field(default=0, description="Which wrong version a confirm ran.")
    imports: bool = False
    import_retried: bool = False
    earlier_run_id: UUID | None = None
    carried: bool = False
    recheck: bool = Field(
        default=False, description="A saved answer checked again, with no model call."
    )
    frame: bool = Field(
        default=False, description="The run also carries the type check of the frame."
    )
    whole: bool = Field(default=False, description="Part of the whole attempt.")
    asked_at: datetime | None = Field(
        default=None,
        description="When the message that made the loop send the call entered it; never after the sending.",
    )
    waiting_since: datetime | None = Field(
        default=None,
        description="The time of the first tick that saw the call, for one with no send time.",
    )
    sent_at: datetime | None = Field(
        default=None,
        description="When the call left the loop; its deadline is counted from here.",
    )
    first_asked_at: datetime | None = Field(
        default=None,
        description=(
            "Test commands only: when this command was first asked, kept when it is asked again. "
            "Without a time at the asking, the first later message that carries one."
        ),
    )


class ModelRepairOrigin(BaseModel):
    """A fault found above the function level: the new lower test, and the gate that found it."""

    model_config = _FROZEN

    gate: str
    check: ModelDoneCheck
    previous_body: str


class ModelGenerationState(BaseModel):
    """The whole stored state of one run."""

    model_config = _FROZEN

    frame_source: str = ""
    type_tool: str = Field(
        default="",
        description="The settings and tool version of the frame's type verdict; every later one must equal it.",
    )
    typed_artifact: str = Field(
        default="",
        description="The digest of the last assembled source that passed the type check at workflow level.",
    )
    continues_run_id: UUID | None = None
    token_budget: int | None = Field(default=None, ge=0, strict=True)
    prior_tokens_in: int = Field(default=0, ge=0)
    prior_tokens_out: int = Field(default=0, ge=0)
    calls_without_usage: int = Field(default=0, ge=0)
    kept_functions: frozenset[str] = frozenset()
    state_version: int | None = None
    phase: EnumRunPhase | None = None
    run_id: UUID
    contract: ModelGenerationContract
    contract_hash: str
    emitted_at: datetime = Field(
        description="The latest time seen: of the run command, then of each runtime tick."
    )
    limits: ModelFunctionGenerationRunLimits
    part_index: int = 0
    sent: int = 0
    defining_modules: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    records: tuple[str, ...] = Field(
        default=(), description="The fields of each record, read from its type."
    )
    bodies: dict[str, str] = Field(default_factory=dict)
    candidates: dict[str, str] = Field(default_factory=dict)
    ready: frozenset[str] = frozenset()
    proven: frozenset[str] = Field(
        default=frozenset(), description="The ids of the proven checks."
    )
    refuted: frozenset[str] = Field(
        default=frozenset(),
        description="Function checks a planted wrong version failed at its own assertion.",
    )
    unproven_joined: tuple[str, ...] = Field(
        default=(),
        description="Joined checks no wrong version can be put to before the parts exist.",
    )

    def open_obligations(self) -> tuple[str, ...]:
        """The deferred checks not proven since."""
        return tuple(c for c in self.unproven_joined if c not in self.proven)

    added_checks: dict[str, tuple[ModelDoneCheck, ...]] = Field(default_factory=dict)
    origins: dict[str, ModelRepairOrigin] = Field(default_factory=dict)
    gates: dict[str, ModelGateState] = Field(default_factory=dict)
    pending: dict[str, ModelPendingCall] = Field(default_factory=dict)
    repairs: dict[str, ModelRepairRecord] = Field(default_factory=dict)
    outcome: EnumRunOutcome | None = None
    tries: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    added_imports: tuple[str, ...] = ()
    whole_attempt: EnumWholeAttempt = EnumWholeAttempt.NOT_USED
    whole_gate: str = ""
    whole_bodies: dict[str, str] = Field(default_factory=dict)
    whole_failed: bool = False

    @field_validator("outcome", mode="before")
    @classmethod
    def _old_rows(cls, value: object) -> object:
        # A row stored before "works" needed a runtime verdict closed on tests alone.
        return EnumRunOutcome.TESTS_PASSED if value == "works" else value

    def distrust(self) -> str:
        """Why this stored state is not to be acted on, or an empty text."""
        if self.state_version is None:
            return "the stored state carries no version"
        if self.state_version != STATE_VERSION:
            return f"the stored state has version {self.state_version}, not {STATE_VERSION}"
        if self.contract_hash != self.contract.digest():
            return "the stored contract digest is not the digest of the stored contract"
        if self.phase is None or (self.phase is EnumRunPhase.CLOSED) != (
            self.outcome is not None
        ):
            return "the stored phase does not fit the stored outcome"
        return ""


#: The key of the one row that lists the open runs, for the runtime tick to reach them.
OPEN_RUNS_KEY = "open-runs"


class ModelGenerationRunAdmitted(BaseModel):
    """Event: a run command with the stored limits read for it (None when unread)."""

    model_config = _FROZEN

    request: ModelGenerationRunRequest
    limits: ModelFunctionGenerationOverlay | None = None
    admitted_at: datetime | None = Field(
        default=None, description="When the run command entered the loop."
    )

    @property
    def job_key(self) -> str:
        return job_key_of(self.request.correlation_id)


class ModelGenerationAnswered(ModelDelegationCompleted):
    """A completed delegation, keyed to the run that asked it."""

    @property
    def job_key(self) -> str:
        return job_key_of(self.correlation_id)


class ModelGenerationUnanswered(ModelDelegationFailed):
    """A failed delegation, keyed to the run that asked it."""

    @property
    def job_key(self) -> str:
        return job_key_of(self.correlation_id)


class ModelGenerationTick(ModelRuntimeTick):
    """The runtime tick, folded into the row that lists the open runs."""

    @property
    def job_key(self) -> str:
        return OPEN_RUNS_KEY


class ModelGenerationCheckDue(ModelGenerationRunKeyed):
    """Event: a tick's time, for one open run."""

    model_config = _FROZEN

    run_id: UUID
    now: datetime


class ModelGenerationCallSent(ModelGenerationRunKeyed):
    """Event: a call of a run was handed out, at the time it left."""

    model_config = _FROZEN

    run_id: UUID
    call_id: UUID
    sent_at: datetime


class ModelGenerationEarlierRunDue(BaseModel):
    """Request the named pass by its own key, on behalf of a different run."""

    model_config = _FROZEN

    correlation_id: UUID
    run_id: UUID
    earlier_run_id: UUID


class ModelGenerationEarlierRunFound(ModelGenerationRunKeyed):
    """Snapshot of the previous pass, routed only to the new run."""

    model_config = _FROZEN

    correlation_id: UUID
    run_id: UUID
    earlier_run_id: UUID
    run: ModelGenerationState | None = None
    unread: str = ""


class ModelGenerationReplyArrived(BaseModel):
    """Event: a reply to a call, at the time it entered the loop.

    The reply is carried as its sender wrote it: no sender and no reader of a reply type changes.
    """

    model_config = _FROZEN

    arrived_at: datetime
    answered: ModelGenerationAnswered | None = None
    unanswered: ModelGenerationUnanswered | None = None
    tested: ModelTestRunCompleted | None = None
    earlier: ModelGenerationEarlierRunFound | None = None

    @model_validator(mode="after")
    def _one_reply(self) -> ModelGenerationReplyArrived:
        if (
            sum(
                r is not None
                for r in (self.answered, self.unanswered, self.tested, self.earlier)
            )
            != 1
        ):
            raise ValueError("exactly one reply arrives")
        return self

    @property
    def reply(
        self,
    ) -> (
        ModelGenerationAnswered
        | ModelGenerationUnanswered
        | ModelTestRunCompleted
        | ModelGenerationEarlierRunFound
    ):
        reply = self.answered or self.unanswered or self.tested or self.earlier
        assert reply is not None
        return reply

    @property
    def job_key(self) -> str:
        return self.reply.job_key


class ModelGenerationPageDue(BaseModel):
    """Event: a tick asks for the next page of stored runs."""

    model_config = _FROZEN

    after: str = Field(
        default="", description="The row key the page starts after; empty at the start."
    )


class ModelGenerationOpenRunsFound(BaseModel):
    """Event: the open runs one page of the stored run state holds."""

    model_config = _FROZEN

    after: str = ""
    next_after: str = Field(
        default="", description="Where the next page starts; empty to start again."
    )
    run_ids: tuple[UUID, ...] = ()
    unread: str = Field(default="", description="Why no page was read.")

    @property
    def job_key(self) -> str:
        return OPEN_RUNS_KEY


class ModelGenerationReduceInput(BaseModel):
    """The stored state (None before the run request) and one message."""

    model_config = _FROZEN

    state: ModelGenerationState | None
    message: (
        ModelGenerationRunRequest
        | ModelDelegationResult
        | ModelGenerationEarlierRunFound
        | ModelTestRunCompleted
        | ModelRuntimeTick
        | ModelGenerationCheckDue
        | ModelGenerationCallSent
    )
    limits: ModelFunctionGenerationOverlay | None = None
    arrived_at: datetime | None = Field(
        default=None,
        description=(
            "When the message entered the loop. A reply past the deadline of its call is not taken, "
            "and the calls sent for this message are counted from no earlier than this."
        ),
    )


class ModelGenerationReduceOutput(BaseModel):
    """The next state, the commands and events to send, and why a message was dropped."""

    model_config = _FROZEN

    state: ModelGenerationState | None
    emissions: tuple[
        ModelGenerationEarlierRunDue
        | ModelDelegationRequest
        | ModelTestRunRequest
        | ModelGenerationTaskRequested
        | ModelGenerationVerdict
        | ModelGenerationEnded,
        ...,
    ] = ()
    dropped: str = ""


class ModelGenerationStateReduced(BaseModel):
    """Event: a run's row changed; what to send, and whether the run is still open."""

    model_config = _FROZEN

    run_id: UUID
    open: bool
    emissions: tuple[
        ModelDelegationRequest
        | ModelTestRunRequest
        | ModelGenerationTaskRequested
        | ModelGenerationVerdict
        | ModelGenerationEnded,
        ...,
    ] = ()

    @property
    def job_key(self) -> str:
        return OPEN_RUNS_KEY


class ModelGenerationRow(BaseModel):
    """One stored row. ``tenant_id``, ``state`` and ``in_flight`` are the runtime's columns."""

    model_config = _FROZEN

    job_key: str
    tenant_id: str = ""
    state: str
    in_flight: bool = False
    run: ModelGenerationState | None = None
    open_runs: tuple[UUID, ...] = ()
    page_after: str = Field(
        default="",
        description="Where the next search of the stored runs starts; kept on the row of open runs.",
    )
    unread_run: str = Field(
        default="",
        description="The run of a row this code could not read, kept as it was; the run is ended.",
    )
    refused: ModelGenerationEnded | None = Field(
        default=None,
        description="The end of a run refused before it had a state, told again on a replay.",
    )


__all__ = [
    "OPEN_RUNS_KEY",
    "STATE_VERSION",
    "TYPE_CHECK",
    "EnumCheckFailure",
    "EnumGateStatus",
    "EnumGenerationLevel",
    "EnumRunOutcome",
    "EnumRunPhase",
    "EnumWholeAttempt",
    "ModelCaseObservation",
    "ModelCheckResult",
    "ModelFailedAnswer",
    "ModelGateState",
    "ModelGenerationAnswered",
    "ModelGenerationCallSent",
    "ModelGenerationCheckDue",
    "ModelGenerationEarlierRunDue",
    "ModelGenerationEarlierRunFound",
    "ModelGenerationEnded",
    "ModelGenerationOpenRunsFound",
    "ModelGenerationPageDue",
    "ModelGenerationReduceInput",
    "ModelGenerationReduceOutput",
    "ModelGenerationReplyArrived",
    "ModelGenerationRow",
    "ModelGenerationRunAdmitted",
    "ModelGenerationRunRequest",
    "ModelGenerationState",
    "ModelGenerationStateReduced",
    "ModelGenerationTaskRequested",
    "ModelGenerationTick",
    "ModelGenerationUnanswered",
    "ModelGenerationVerdict",
    "ModelObservedArgument",
    "ModelObservedValue",
    "ModelPendingCall",
    "ModelRepairOrigin",
    "ModelRepairRecord",
    "ModelRuntimeVerdict",
    "ModelTestRunCompleted",
    "ModelTestRunRequest",
    "ModelTypeIdentity",
    "call_id",
    "check_mark",
    "failure_of",
    "job_key_of",
    "run_reading",
    "sources_digest",
]
