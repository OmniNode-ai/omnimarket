# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Collect one change's delivery evidence in one bracketed read and hand on one record.

Every source is read once with its completion time, the head is read again after the last source, and a source
that fails is stored as not read. Nothing here marks, merges, comments, dispatches or chooses a next step.
"""

import re
from collections.abc import Callable, Collection, Sequence
from datetime import datetime, timedelta
from functools import partial
from typing import Any, Literal
from uuid import UUID

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.handlers.ledger_row_grammar import Row, parse_row
from omnimarket.models.model_github_gateway_io import (
    MAX_LIST_LIMIT,
    ModelCheckRun,
    ModelCommitCheckRunsResult,
    ModelCommitStatusesResult,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
    ModelOpenPrFact,
    ModelOpenPrFactsResult,
    ModelRunJob,
    ModelRunJobsResult,
    ModelWorkflowRunsResult,
    ModelWorkflowRunSummary,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation as Operation,
)
from omnimarket.models.model_required_contexts_query import (
    ModelRequiredContextsAnswer,
    ModelRequiredContextsQuery,
)
from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_read_request import (
    ModelPrStateReadRequest,
)
from omnimarket.models.pr_state.model_pr_state_read_result import (
    ModelPrStateReadFresh,
    ModelPrStateReadResult,
    ModelPrStateReadStale,
)
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.rsd_delivery.model_evidence_after_merge import (
    ModelAfterMerge,
    UseReading,
)
from omnimarket.models.rsd_delivery.model_evidence_checks import (
    CheckVerdict,
    ModelChecks,
    ModelFailingCheck,
    RedCause,
)
from omnimarket.models.rsd_delivery.model_evidence_history import ModelHistory
from omnimarket.models.rsd_delivery.model_evidence_identity import (
    ChangeState,
    ModelIdentity,
    ModelPeople,
)
from omnimarket.models.rsd_delivery.model_evidence_reading import (
    ModelSourceReading,
    ReadingState,
)
from omnimarket.models.rsd_delivery.model_evidence_readings import (
    ModelProofAnswer,
    ModelReaderRow,
    ModelReadings,
    ReaderVerdict,
)
from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord
from omnimarket.models.rsd_delivery.model_evidence_standing_orders import (
    ModelStandingOrder,
    ModelStandingOrders,
)
from omnimarket.models.scm import (
    EnumScmLocalRead,
    ModelScmLocalReadRequest,
    ModelScmLocalReadResult,
)
from omnimarket.models.work_ledger_query import (
    DEFAULT_POINT_PAGE_SIZE,
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerOpenClaim,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_pytest_failure_digest_compute import EnumPytestRunOutcome
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_parts import (
    RED_TIMING,
    REQUIRED_ROLLUP,
    HandlerProjectionPage,
    ProjectionPageError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_reads import (
    HandlerLedgerWindow,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_evidence_unavailable import (
    EvidenceUnavailableError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_required_rollup import (
    ModelRequiredRollup,
    RequiredListUnreadError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_result import (
    EnumEvidenceRefusal,
    ModelEvidenceSource,
    ModelRsdDeliveryEvidenceResult,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryGateway,
    ProtocolDeliveryLedger,
    ProtocolDeliveryPorts,
    ProtocolDeliveryTicket,
    ProtocolProjectionJudge,
    ProtocolProjectionSource,
    ProtocolRedFacts,
)

read_rows = HandlerLedgerWindow.read_rows

# --- One timed read ---


class ModelTimedRead[T](BaseModel):
    """Internal, before conversion to the delivery contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    at: AwareDatetime
    value: T | None
    error: str | None


def read_once[T](
    clock: Callable[[], datetime],
    read: Callable[[], T],
    *,
    expected: type[T] | None = None,
) -> ModelTimedRead[T]:
    """Stamp completion, including a refusal. A successful empty collection stays empty."""
    try:
        value = read()
        if (
            expected is not None
            and value is not None
            and not isinstance(value, expected)
        ):
            raise EvidenceUnavailableError("unexpected_port_reply")
    except EvidenceUnavailableError as exc:
        return ModelTimedRead(at=clock(), value=None, error=str(exc))
    except Exception as exc:
        # A provider's exception may contain private bodies. Only retain its class.
        return ModelTimedRead(at=clock(), value=None, error=type(exc).__name__)
    return ModelTimedRead(
        at=clock(), value=value, error="missing_result" if value is None else None
    )


# --- Gateway reads ---


class GatewayReads:
    """One instance per pull request. The caller brackets reads with head()."""

    def __init__(self, port: ProtocolDeliveryGateway, repo: str, number: int) -> None:
        self._port = port
        self._repo = repo
        self._number = number

    def _read[T](self, req: ModelGithubGatewayRequest, kind: type[T]) -> T:
        result = self._port.read(req)
        if not isinstance(result, kind):
            raise EvidenceUnavailableError("unexpected_gateway_reply")
        if getattr(result, "repo", None) != self._repo:
            raise EvidenceUnavailableError("wrong_gateway_repo")
        if (
            req.pr_number is not None
            and getattr(result, "pr_number", None) != self._number
        ):
            raise EvidenceUnavailableError("wrong_gateway_number")
        return result

    def head(self) -> ModelMergedPrResult:
        request = ModelGithubGatewayRequest(
            operation=Operation.MERGED_PR,
            repo=self._repo,
            pr_number=self._number,
            include_commits=False,
        )
        return self._read(request, ModelMergedPrResult)

    def facts(self) -> ModelOpenPrFact:
        request = ModelGithubGatewayRequest(
            operation=Operation.OPEN_PR_FACTS, repo=self._repo, limit=MAX_LIST_LIMIT
        )
        page = self._read(request, ModelOpenPrFactsResult)
        matches = [pr for pr in page.prs if pr.number == self._number]
        if len(matches) != 1:
            raise EvidenceUnavailableError("missing_or_ambiguous_open_pr")
        return matches[0]

    def checks(self, head: str) -> ModelCommitCheckRunsResult:
        request = ModelGithubGatewayRequest(
            operation=Operation.COMMIT_CHECK_RUNS,
            repo=self._repo,
            head_sha=head,
            limit=MAX_LIST_LIMIT,
            include_output=False,
        )
        return self._read(request, ModelCommitCheckRunsResult)

    def statuses(self, head: str) -> ModelCommitStatusesResult:
        request = ModelGithubGatewayRequest(
            operation=Operation.COMMIT_STATUSES,
            repo=self._repo,
            head_sha=head,
            limit=MAX_LIST_LIMIT,
        )
        return self._read(request, ModelCommitStatusesResult)

    def runs(self, head: str) -> ModelWorkflowRunsResult:
        request = ModelGithubGatewayRequest(
            operation=Operation.WORKFLOW_RUNS,
            repo=self._repo,
            head_sha=head,
            limit=MAX_LIST_LIMIT,
        )
        return self._read(request, ModelWorkflowRunsResult)

    def jobs(self, run_id: int) -> ModelRunJobsResult:
        request = ModelGithubGatewayRequest(
            operation=Operation.RUN_JOBS,
            repo=self._repo,
            run_id=run_id,
            limit=MAX_LIST_LIMIT,
        )
        result = self._read(request, ModelRunJobsResult)
        if result.run_id != run_id:
            raise EvidenceUnavailableError("wrong_gateway_run")
        return result


# --- Job evidence of a red head ---


class ModelRedFactIdentity(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, strict=True)
    repo: str
    pr_number: int = Field(gt=0)
    head_sha: str = Field(pattern=r"^[0-9a-f]{40}$")


class ModelRedFactRecord(ModelRedFactIdentity):
    job_id: int = Field(gt=0)
    check: str
    digest_kind: str
    failing_step: str | None = None
    outcome: EnumPytestRunOutcome | None = Field(default=None, strict=False)


class ModelRedFacts(ModelRedFactIdentity):
    status: str
    records: list[ModelRedFactRecord]

    def proves_failure(self, job: ModelRunJob, step: str) -> bool:
        matches = [entry for entry in self.records if entry.job_id == job.id]
        if self.status != "found" or len(matches) != 1:
            return False
        fact = matches[0]
        return (
            fact.repo == self.repo
            and fact.pr_number == self.pr_number
            and fact.head_sha == self.head_sha
            and fact.check == job.name
            and fact.failing_step in (None, step)
            and fact.digest_kind == "junit"
            and fact.outcome is EnumPytestRunOutcome.FAILED_CALL
        )


def read_red_facts(
    port: ProtocolRedFacts, repo: str, number: int, head: str
) -> ModelRedFacts:
    request = ModelScmLocalReadRequest(
        read=EnumScmLocalRead.RED_FACTS, repo=repo, pr_number=number
    )
    answer = port.handle(request)
    if (
        not isinstance(answer, ModelScmLocalReadResult)
        or not answer.answered
        or answer.read != request.read
        or answer.repo != repo
        or answer.pr_number != number
    ):
        raise EvidenceUnavailableError("red_facts_unavailable")
    facts = ModelRedFacts.model_validate(answer.result)
    if (
        facts.repo != repo
        or facts.pr_number != number
        or facts.head_sha != head
        or facts.status not in ("not_filled", "found")
    ):
        raise EvidenceUnavailableError("red_facts_mismatch")
    return facts


# --- Rollup and exact failed job ---


def consistent_rollup(ci: ModelRequiredRollup, row: ModelPrStateRow) -> bool:
    """Compare only required names from the same audited branch."""
    names = set(ci.required_names)
    pending = [n for n in row.pending_contexts if n in names]
    red = [n for n in row.red_contexts if n in names]
    expected = "red" if ci.failed else "pending" if ci.pending else "green"
    return (
        ci.repo == row.repo
        and ci.pr_number == row.pr_number
        and ci.total == len(names) > 0
        and ci.total == ci.passed + ci.failed + ci.pending
        and ci.overall == expected
        and row.required_verdict == expected.upper()
        and len(set(pending)) == len(pending) == ci.pending
        and sorted(pending) == sorted(ci.pending_names)
        and all(name.strip() for name in row.pending_contexts)
        and set(row.pending_contexts).isdisjoint(row.red_contexts)
        and len(set(ci.failing_contexts)) == len(ci.failing_contexts) == ci.failed
        and sorted(ci.failing_contexts) == sorted(red)
        and all(name.strip() for name in ci.failing_contexts)
    )


def _started(check: ModelCheckRun) -> tuple[datetime, int]:
    try:
        instant = datetime.fromisoformat(check.started_at or "")
    except ValueError as exc:
        raise EvidenceUnavailableError("check_start_unread") from exc
    if instant.tzinfo is None:
        raise EvidenceUnavailableError("check_start_has_no_zone")
    return instant, check.id


def latest_check(
    page: ModelCommitCheckRunsResult, head: str, name: str
) -> ModelCheckRun:
    """Never let an earlier failure survive a superseding run."""
    if page.head_sha != head or page.truncated:
        raise EvidenceUnavailableError("incomplete_check_history")
    checks = [c for c in page.check_runs if c.name == name]
    if not checks or len({c.app_slug for c in checks}) != 1:
        raise EvidenceUnavailableError("ambiguous_or_missing_check")
    latest = max(checks, key=_started)
    if latest.status != "completed" or latest.conclusion != "failure":
        raise EvidenceUnavailableError("no_finished_failure")
    return latest


def exact_job(
    head: str,
    check: ModelCheckRun,
    workflows: ModelWorkflowRunsResult,
    pages: Sequence[ModelRunJobsResult],
) -> tuple[ModelWorkflowRunSummary, ModelRunJob]:
    """A repeated name cannot tie a job to a check. Bind by ID and attempt."""
    if workflows.truncated:
        raise EvidenceUnavailableError("incomplete_workflows")
    relevant = [r for r in workflows.runs if r.head_sha == head]
    runs = {r.id: r for r in relevant}
    if len(runs) != len(relevant) or sorted(p.run_id for p in pages) != sorted(runs):
        raise EvidenceUnavailableError("incomplete_or_duplicate_runs")
    matches: list[tuple[ModelWorkflowRunSummary, ModelRunJob]] = []
    for page in pages:
        if page.truncated or page.repo != workflows.repo:
            raise EvidenceUnavailableError("incomplete_or_unrelated_jobs")
        run = runs[page.run_id]
        matches.extend((run, job) for job in page.jobs if job.id == check.id)
    if len(matches) != 1:
        raise EvidenceUnavailableError("ambiguous_or_missing_job")
    run, job = matches[0]
    if (
        job.run_attempt != run.run_attempt
        or job.run_attempt < 1
        or job.name != check.name
        or job.status != "completed"
        or job.conclusion != "failure"
    ):
        raise EvidenceUnavailableError("job_disagrees_with_check")
    return run, job


# --- Check history of one head ---


class ModelRedHistory(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    head: str
    checks: ModelTimedRead[ModelCommitCheckRunsResult]
    runs: ModelTimedRead[ModelWorkflowRunsResult]
    pages: tuple[ModelTimedRead[ModelRunJobsResult], ...]

    def locate(self, name: str) -> tuple[ModelWorkflowRunSummary, ModelRunJob]:
        if self.checks.value is None or self.runs.value is None:
            raise EvidenceUnavailableError("history_unread")
        check = latest_check(self.checks.value, self.head, name)
        pages = [p.value for p in self.pages if p.value is not None]
        if len(pages) != len(self.pages):
            raise EvidenceUnavailableError("jobs_unread")
        return exact_job(self.head, check, self.runs.value, pages)


def read_history(
    gateway: GatewayReads,
    head: str,
    clock: Callable[[], datetime],
    checks: ModelTimedRead[ModelCommitCheckRunsResult],
) -> ModelRedHistory:
    runs = read_once(clock, partial(gateway.runs, head))
    ids: set[int] = set()
    if runs.value is not None and not runs.value.truncated:
        ids = {r.id for r in runs.value.runs if r.head_sha == head}
    pages = tuple(read_once(clock, partial(gateway.jobs, i)) for i in sorted(ids))
    return ModelRedHistory(head=head, checks=checks, runs=runs, pages=pages)


# --- Ticket and ledger rows ---


def title_ticket(title: str) -> str:
    tickets: set[str] = set(re.findall(r"\bOMN-[0-9]+\b", title))
    if len(tickets) != 1:
        raise EvidenceUnavailableError("ticket_not_unique")
    return tickets.pop()


def read_ticket(port: ProtocolDeliveryTicket, ticket: str) -> ModelCreateTicketResult:
    reply = port.handle(
        ModelCreateTicketRequest(
            operation=EnumTicketOperation.READ, ticket_id=ticket, max_age_s=0
        )
    )
    if (
        not isinstance(reply, ModelCreateTicketResult)
        or reply.status != "read"
        or reply.operation is not EnumTicketOperation.READ
        or reply.ticket_id != ticket
        or not reply.ticket_status.strip()
    ):
        raise EvidenceUnavailableError("ticket_read_mismatch")
    return reply


# --- Open claims ---


def _contains(cell: str, value: str) -> bool:
    return any(part.strip() == value for part in cell.split(","))


def matching_claims(
    claims: Sequence[ModelWorkLedgerOpenClaim],
    *,
    repo: str,
    number: int,
    ticket: str,
) -> tuple[ModelWorkLedgerOpenClaim, ...]:
    """The rows selector matches substrings. Keep only exact structured references."""
    refs = {f"{name}#{number}" for name in (repo, repo.rsplit("/", 1)[-1])}
    return tuple(
        c
        for c in claims
        if _contains(c.ticket, ticket)
        and (c.pr == "none" or any(_contains(c.pr, ref) for ref in refs))
    )


def claim_lanes(rows: Sequence[ModelWorkLedgerRowRecord]) -> tuple[str, ...]:
    names: set[str] = set()
    for row in rows:
        if row.row_type != "CLAIM":
            continue
        if not row.row_lane:
            raise EvidenceUnavailableError("missing_claim_lane")
        names.add(row.row_lane)
    return tuple(sorted(names))


def confirm_lane(
    port: ProtocolDeliveryLedger, *, correlation_id: UUID, lane: str
) -> tuple[ModelWorkLedgerOpenClaim, ...]:
    """Use the ledger's own closing rules. A partial lane cannot exclude another owner."""
    request = ModelWorkLedgerQueryRequest(
        correlation_id=correlation_id,
        query=EnumWorkLedgerQueryKind.OPEN_CLAIMS,
        lane=lane,
        page_size=DEFAULT_POINT_PAGE_SIZE,
        lines_only=False,
    )
    reply = port.handle(request)
    if (
        not isinstance(reply, ModelWorkLedgerQueryResult)
        or reply.query != request.query
        or reply.correlation_id != correlation_id
        or reply.status != "ok"
        or reply.error is not None
        or reply.refusal is not None
        or reply.truncated
        or reply.next_cursor is not None
        or reply.matched != len(reply.open_claims)
    ):
        raise EvidenceUnavailableError("claim_read_incomplete")
    for claim in reply.open_claims:
        if (
            claim.lane != lane
            or claim.claim.row_type != "CLAIM"
            or claim.claim.row_lane != lane
            or not claim.claim.row_id
        ):
            raise EvidenceUnavailableError("claim_identity_mismatch")
    return reply.open_claims


# --- Projection row ---


class ProjectionRead:
    def __init__(
        self,
        source: ProtocolProjectionSource,
        judge: ProtocolProjectionJudge,
        policy: ModelPrStateReadPolicy,
        clock: Callable[[], datetime],
        max_pages: int,
    ) -> None:
        self._source = source
        self._judge = judge
        self._policy = policy
        self._clock = clock
        self._max_pages = max_pages

    def read(self, repo: str, number: int) -> ModelPrStateRow:
        topic = self._policy.projection_topic
        try:
            page = HandlerProjectionPage.read_projection_page(
                self._source, topic, repo, number, self._max_pages
            )
        except ProjectionPageError as exc:
            raise EvidenceUnavailableError(str(exc)) from exc
        # Filtering by the other source's head would hide a moved revision.
        now = self._clock()
        if (
            not page.rows
            or now.utcoffset() is None
            or any(r.observed_at.utcoffset() is None for r in page.rows)
        ):
            raise EvidenceUnavailableError("projection_time_unread")
        newest = page.latest_event_at
        if newest is None:
            raise EvidenceUnavailableError("projection_time_unread")
        if not 0 <= (now - newest).total_seconds() <= self._policy.max_row_age_seconds:
            raise EvidenceUnavailableError("projection_page_stale")
        judgment = self._judge.handle(
            ModelPrStateReadRequest(
                repo=repo, pr_number=number, page=page, now=now, policy=self._policy
            )
        )
        if not isinstance(judgment, ModelPrStateReadResult):
            raise EvidenceUnavailableError("projection_judgment_unread")
        answer = judgment.result
        if isinstance(answer, ModelPrStateReadFresh):
            row = answer.row
        elif isinstance(answer, ModelPrStateReadStale):
            # The page is current. Recover only the row named by this observation.
            targets = [
                r
                for r in page.rows
                if (r.repo, r.pr_number, r.observed_at)
                == (answer.repo, answer.pr_number, answer.observed_at)
            ]
            if len(targets) != 1:
                raise EvidenceUnavailableError("ambiguous_projection")
            row = targets[0]
        else:
            raise EvidenceUnavailableError(f"projection_{answer.outcome.value.lower()}")
        if (
            row.repo != repo
            or row.pr_number != number
            or row not in page.rows
            or row.observed_at > now
            or answer.row_age_seconds < 0
        ):
            raise EvidenceUnavailableError("projection_row_mismatch")
        if any(
            other.repo == repo
            and other.pr_number == number
            and other.observed_at >= row.observed_at
            and other != row
            for other in page.rows
        ):
            raise EvidenceUnavailableError("ambiguous_projection")
        return row


# --- One collection of every source ---

type Rows = tuple[ModelWorkLedgerRowRecord, ...]
type Claims = tuple[ModelWorkLedgerOpenClaim, ...]


class ModelSourceReads(BaseModel):
    """Local to one handler invocation. Only selected evidence crosses the port."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    before: ModelTimedRead[ModelMergedPrResult]
    after: ModelTimedRead[ModelMergedPrResult]
    projection: ModelTimedRead[ModelPrStateRow]
    facts: ModelTimedRead[ModelOpenPrFact]
    checks: ModelTimedRead[ModelRequiredRollup]
    jobs: ModelTimedRead[ModelCommitCheckRunsResult]
    statuses: ModelTimedRead[ModelCommitStatusesResult]
    required: ModelTimedRead[ModelRequiredContextsAnswer]
    history: ModelRedHistory | None
    red_facts: ModelTimedRead[ModelRedFacts] | None
    red_answers: dict[str, ModelTimedRead[bool]]
    ticket_id: ModelTimedRead[str]
    ticket: ModelTimedRead[ModelCreateTicketResult]
    proof: ModelTimedRead[ModelProofObservation]
    by_pr: ModelTimedRead[Rows]
    by_ticket: ModelTimedRead[Rows]
    claims: ModelTimedRead[Claims]
    standing_orders: ModelTimedRead[tuple[ModelStandingOrder, ...]]


def _require[T](read: ModelTimedRead[T]) -> T:
    if read.value is None:
        raise EvidenceUnavailableError("dependency_unread")
    return read.value


def _ticket(
    head: ModelTimedRead[ModelMergedPrResult],
    facts: ModelTimedRead[ModelOpenPrFact],
    row: ModelTimedRead[ModelPrStateRow],
) -> str:
    if _require(head).state.upper() == "OPEN":
        return title_ticket(_require(facts).title)
    return title_ticket(_require(row).title)


def _claims(
    ports: ProtocolDeliveryPorts,
    correlation_id: UUID,
    pr: ModelTimedRead[Rows],
    ticket: ModelTimedRead[Rows],
) -> Claims:
    lanes = claim_lanes(_require(pr) + _require(ticket))
    return tuple(
        claim
        for lane in lanes
        for claim in confirm_lane(
            ports.ledger, correlation_id=correlation_id, lane=lane
        )
    )


def _all_orders(
    ports: ProtocolDeliveryPorts,
) -> tuple[ModelStandingOrder, ...] | None:
    port = ports.standing_orders
    if port is None:
        raise EvidenceUnavailableError("standing_orders_unbound")
    orders = port.all_orders()
    if orders is None:
        return None
    if not isinstance(orders, tuple) or not all(
        isinstance(order, ModelStandingOrder) for order in orders
    ):
        raise EvidenceUnavailableError("unexpected_port_reply")
    if len({order.source_id for order in orders}) != len(orders):
        raise EvidenceUnavailableError("standing_orders_repeated_source_id")
    return orders


def collect(
    ports: ProtocolDeliveryPorts, repo: str, number: int, correlation_id: UUID
) -> ModelSourceReads:
    clock = ports.now
    gateway = GatewayReads(ports.gateway, repo, number)
    before = read_once(clock, gateway.head)
    row = read_once(
        clock, lambda: ports.project(repo, number), expected=ModelPrStateRow
    )
    facts = read_once(clock, gateway.facts)
    jobs = read_once(clock, lambda: gateway.checks(_require(before).head_sha))
    statuses = read_once(clock, lambda: gateway.statuses(_require(before).head_sha))
    required = read_once(
        clock,
        lambda: ports.required_contexts.handle(
            ModelRequiredContextsQuery(repo=repo, branch=_require(before).base_ref)
        ),
        expected=ModelRequiredContextsAnswer,
    )

    def rollup() -> ModelRequiredRollup:
        try:
            return REQUIRED_ROLLUP.required_rollup(
                repo=repo,
                number=number,
                base=_require(before).base_ref,
                head=_require(before).head_sha,
                required=_require(required),
                checks=_require(jobs),
                statuses=_require(statuses),
                now=clock(),
                ci_read_at=_require(row).ci_read_at,
                required_names_max_age=ports.required_names_max_age,
            )
        except RequiredListUnreadError as exc:
            raise EvidenceUnavailableError(str(exc)) from exc

    checks = read_once(clock, rollup)
    history = None
    reds = None
    answers: dict[str, ModelTimedRead[bool]] = {}
    if before.value and checks.value and checks.value.failed:
        head = before.value.head_sha

        def ask(end: str, starts: tuple[str, ...]) -> bool:
            supplier = ports.red_answer
            if supplier is None:
                raise EvidenceUnavailableError("red_answer_unbound")
            return supplier.red_answered_by_later_pending(end, starts)

        timing = RED_TIMING.red_timing(checks.value, _require(jobs), head)
        for name, (end, starts) in timing.items():
            answers[name] = read_once(clock, partial(ask, end, starts), expected=bool)
        history = read_history(gateway, head, clock, jobs)
        reds = read_once(
            clock, lambda: read_red_facts(ports.red_facts, repo, number, head)
        )
    key = read_once(clock, lambda: _ticket(before, facts, row))
    ticket = read_once(clock, lambda: read_ticket(ports.tracker, _require(key)))
    policy = read_once(clock, lambda: (ports.ledger_window, ports.max_pages))

    def rows(*, pr: str | None = None, ticket: str | None = None) -> Rows:
        if policy.value is None:
            raise EvidenceUnavailableError(policy.error or "ledger_policy_unread")
        window, limit = policy.value
        if not isinstance(window, timedelta):
            raise EvidenceUnavailableError("invalid_ledger_window_or_selector")
        if type(limit) is not int or limit < 1:
            raise EvidenceUnavailableError("invalid_ledger_page_limit")
        return read_rows(
            ports.ledger,
            correlation_id=correlation_id,
            since=policy.at - window,
            until=policy.at,
            max_pages=limit,
            pr=pr,
            ticket=ticket,
        )

    by_pr = read_once(clock, lambda: rows(pr=f"{repo.rsplit('/', 1)[-1]}#{number}"))
    by_ticket = read_once(clock, lambda: rows(ticket=_require(key)))
    claims = read_once(clock, lambda: _claims(ports, correlation_id, by_pr, by_ticket))
    proof = read_once(
        clock,
        lambda: ports.proof.read(
            repo, number, _require(before).base_ref, _require(before).head_sha
        ),
        expected=ModelProofObservation,
    )
    standing = read_once(clock, lambda: _all_orders(ports))
    after = read_once(clock, gateway.head)
    return ModelSourceReads(
        before=before,
        after=after,
        projection=row,
        facts=facts,
        checks=checks,
        history=history,
        jobs=jobs,
        statuses=statuses,
        required=required,
        red_facts=reds,
        red_answers=answers,
        ticket_id=key,
        ticket=ticket,
        proof=proof,
        by_pr=by_pr,
        by_ticket=by_ticket,
        claims=claims,
        standing_orders=standing,
    )


# --- Source times and errors ---


def reading[T](
    read: ModelTimedRead[T],
    value: str | None = None,
    *,
    error: str | None = None,
    stale: bool = False,
) -> ModelSourceReading:
    issue = read.error or error
    if read.value is None and not issue:
        issue = "missing_result"
    return ModelSourceReading(
        value=None if issue else value,
        state=ReadingState.not_read if issue else ReadingState.read,
        error=issue,
        read_at=read.at,
        stale=stale,
    )


def capture_sources(reads: ModelSourceReads) -> tuple[ModelEvidenceSource, ...]:
    entries: list[ModelEvidenceSource] = []

    def add[T](
        name: str,
        read: ModelTimedRead[T],
        value: str | None = None,
        *,
        error: str | None = None,
    ) -> None:
        entries.append(
            ModelEvidenceSource(name=name, reading=reading(read, value, error=error))
        )

    before, after, row = reads.before.value, reads.after.value, reads.projection.value
    add("merged_pr", reads.before, before.head_sha if before else None)
    add("pr_state", reads.projection, row.head_sha if row else None)
    if row and row.observed_at.utcoffset() is not None:
        add(
            "pr_state_age_seconds",
            reads.projection,
            str((reads.projection.at - row.observed_at).total_seconds()),
        )
    add(
        "open_pr_facts",
        reads.facts,
        reads.facts.value.head_sha if reads.facts.value else None,
    )
    if before and before.state.upper() in {"CLOSED", "MERGED"}:
        add(
            "draft_from_pr_state",
            reads.projection,
            str(row.draft).lower() if row else None,
        )
    ci = reads.checks.value
    add(
        "ci_checks",
        reads.checks,
        ci.overall if ci else None,
        error="rollup_unread" if ci and ci.overall == "unread" else None,
    )
    add("commit_check_runs", reads.jobs)
    add("commit_statuses", reads.statuses)
    add("required_contexts", reads.required)
    if reads.history:
        add("workflow_runs", reads.history.runs)
        for index, page in enumerate(reads.history.pages):
            add(
                f"run_jobs.{index}",
                page,
                str(page.value.run_id) if page.value else None,
            )
    if reads.red_facts:
        add("red_facts", reads.red_facts)
    for name, response in reads.red_answers.items():
        value = None if response.value is None else str(response.value).lower()
        add(f"red_answered_by_later_pending.{name}", response, value)
    add("ticket_from_title", reads.ticket_id, reads.ticket_id.value)
    add("ticket_read", reads.ticket)
    add("rows_by_pr", reads.by_pr)
    add("rows_by_ticket", reads.by_ticket)
    add("open_claims", reads.claims)
    add("proof", reads.proof)
    orders = reads.standing_orders.value
    add(
        "standing_orders",
        reads.standing_orders,
        None if orders is None else str(len(orders)),
    )
    add("merged_pr_after", reads.after, after.head_sha if after else None)
    return tuple(entries)


# --- Identity of the change ---


def _state(pr: ModelMergedPrResult) -> ChangeState:
    state = pr.state.upper()
    if not pr.base_ref.strip() or not re.fullmatch("[0-9a-f]{40}", pr.head_sha):
        raise EvidenceUnavailableError("missing_head_or_base")
    if pr.merged:
        if state != "MERGED" or not re.fullmatch(
            "[0-9a-f]{40}", pr.merge_commit_sha or ""
        ):
            raise EvidenceUnavailableError("invalid_merge")
        return ChangeState.merged
    if state == "OPEN":
        return ChangeState.open
    if state == "CLOSED":
        return ChangeState.closed_without_merge
    raise EvidenceUnavailableError("unknown_state")


def _consistent_state(
    before: ModelMergedPrResult, after: ModelMergedPrResult, row: ModelPrStateRow
) -> ChangeState:
    state = _state(before)
    if not re.fullmatch("[0-9a-f]{40}", row.head_sha):
        raise EvidenceUnavailableError("projection_head_missing")
    if (before.repo, before.pr_number) != (row.repo, row.pr_number):
        raise EvidenceUnavailableError("wrong_projection_subject")
    if (before.repo, before.pr_number) != (after.repo, after.pr_number):
        raise EvidenceUnavailableError("subject_changed")
    if (
        _state(after) != state
        or before.base_ref != after.base_ref
        or before.merge_commit_sha != after.merge_commit_sha
    ):
        raise EvidenceUnavailableError("subject_changed")
    if row.base != before.base_ref or row.state.value != before.state.lower():
        raise EvidenceUnavailableError("projection_disagrees")
    return state


def _draft(
    state: ChangeState,
    before: ModelMergedPrResult,
    row: ModelPrStateRow,
    facts: ModelOpenPrFact | None,
) -> bool:
    if state == ChangeState.open:
        if facts is None:
            raise EvidenceUnavailableError("open_pr_facts_unread")
        if (
            facts.head_sha != before.head_sha
            or facts.base_ref != before.base_ref
            or facts.draft != row.draft
        ):
            raise EvidenceUnavailableError("open_pr_facts_disagree")
        return facts.draft
    return row.draft


def identity(reads: ModelSourceReads) -> ModelIdentity:
    before, after = reads.before.value, reads.after.value
    row, facts = reads.projection.value, reads.facts.value
    if before is None or after is None or row is None:
        raise EvidenceUnavailableError("identity_unread")
    state = _consistent_state(before, after, row)
    draft = _draft(state, before, row, facts)
    if reads.ticket_id.value is None or reads.ticket.value is None:
        raise EvidenceUnavailableError("ticket_unread")
    return ModelIdentity(
        head_source_one=reading(reads.projection, row.head_sha),
        head_source_two=reading(reads.before, before.head_sha),
        head_after=reading(reads.after, after.head_sha),
        base=before.base_ref,
        ticket_candidates=(reads.ticket_id.value,),
        draft=draft,
        state=state,
        merge_revision=before.merge_commit_sha if before.merged else None,
    )


# --- Owners, proof and workers ---


def people(reads: ModelSourceReads) -> ModelPeople:
    """An open claim is owned by its lane. Keep separate claims even on one lane."""
    subject, ticket = reads.before.value, reads.ticket_id.value
    if reads.claims.value is None or subject is None or ticket is None:
        return ModelPeople(
            source=reading(reads.claims, error="claim_subject_unread"),
            writer_lane=None,
            owner_candidates=(),
        )
    matches = matching_claims(
        reads.claims.value, repo=subject.repo, number=subject.pr_number, ticket=ticket
    )
    lanes = tuple(sorted(c.lane for c in matches))
    if any(not lane.strip() or lane != lane.strip() for lane in lanes):
        return ModelPeople(
            source=reading(reads.claims, error="invalid_claim_lane"),
            writer_lane=None,
            owner_candidates=(),
        )
    return ModelPeople(
        source=reading(reads.claims),
        writer_lane=lanes[0] if len(lanes) == 1 else None,
        owner_candidates=lanes,
    )


def proof_answer(reads: ModelSourceReads) -> ModelProofAnswer:
    """The proof query targeted the first gateway head, even if the last differs."""
    gate = reads.proof.value
    subject = reads.before.value
    head = subject.head_sha if subject else None
    if gate is None or not gate.ledger_checked or not head:
        return ModelProofAnswer(
            source=reading(reads.proof, error="proof_unreadable"),
            head=head,
            passed=None,
            reasons=(),
        )
    return ModelProofAnswer(
        source=reading(reads.proof, gate.answer),
        head=head,
        passed=gate.answer == "PROVEN",
        reasons=tuple(reason.code for reason in gate.reasons),
    )


def unobserved_workers() -> ModelAfterMerge:
    """There is no authorized worker or real-use reader in the initial source set."""
    return ModelAfterMerge(workers=(), use_state=UseReading.not_read, uses=())


# --- Reader rows ---

_KEYS = ("pr", "ticket", "head", "lane", "principal", "via", "verdict", "binding")
# The ledger append writes ``via=bus:<host>``; a relayed row says ``relay:<host>``.
_READER_TRANSPORT = re.compile(r"(?:bus|relay)(?::[A-Za-z0-9_.-]+)?")


def joined_rows(reads: ModelSourceReads) -> Rows:
    """Same point may appear in both selectors. Divergent copies are not two votes."""
    left, right = reads.by_pr, reads.by_ticket
    if left.value is None or right.value is None:
        raise EvidenceUnavailableError(left.error or right.error or "ledger_not_read")
    unique: dict[str, ModelWorkLedgerRowRecord] = {}
    for item in (*left.value, *right.value):
        if unique.setdefault(item.row_id, item) != item:
            raise EvidenceUnavailableError("ledger_selectors_disagree")
    return tuple(unique[key] for key in sorted(unique))


def _attributed(item: ModelWorkLedgerRowRecord, row: Row) -> ModelReaderRow:
    lane = row.token("lane")
    if (
        not lane
        or item.row_lane != lane
        or item.row_type != row.row_type
        or item.raw_row.partition("\n")[0] != item.text
        or not _READER_TRANSPORT.fullmatch(row.token("via") or "")
        or not row.token("principal")
        or any(len(row.fields.get(key, ())) > 1 for key in _KEYS)
    ):
        raise EvidenceUnavailableError("reader_identity_unread")
    head = row.token("head") or ""
    verdict = row.token("verdict")
    if not re.fullmatch("[a-f0-9]{40}", head) or verdict not in ("accepted", "refused"):
        raise EvidenceUnavailableError("reader_verdict_unread")
    return ModelReaderRow(lane=lane, verdict=ReaderVerdict(verdict), head=head)


def _verdicts(reads: ModelSourceReads) -> tuple[ModelReaderRow, ...]:
    pr = reads.before.value
    ticket = reads.ticket_id.value
    if not pr or not ticket:
        raise EvidenceUnavailableError("reader_subject_unread")
    refs = {f"{name}#{pr.pr_number}" for name in (pr.repo, pr.repo.rsplit("/", 1)[-1])}
    out = []
    for item in joined_rows(reads):
        if item.row_type not in ("TERMINAL", "CORRECTION", "STATUS"):
            continue
        row = parse_row(item.text)
        if row is None:
            raise EvidenceUnavailableError("reader_row_invalid")
        if "verdict" not in row.fields:
            continue
        references = {
            part.strip()
            for cell in row.fields.get("pr", [])
            for part in cell.split(",")
        }
        if refs.isdisjoint(references):
            continue
        if row.token("pr") not in refs or len(row.fields["pr"]) != 1:
            raise EvidenceUnavailableError("reader_subject_ambiguous")
        if row.token("ticket") != ticket:
            raise EvidenceUnavailableError("reader_ticket_mismatch")
        if "binding" in row.fields:
            # A single criterion can never establish a whole-head acceptance.
            if row.token("verdict") == "accepted" and len(row.fields["verdict"]) == 1:
                continue
            raise EvidenceUnavailableError("criterion_verdict_unresolved")
        out.append(_attributed(item, row))
    return tuple(out)


def readings(reads: ModelSourceReads) -> ModelReadings:
    stamp = max((reads.by_pr, reads.by_ticket), key=lambda result: result.at)
    error = None
    try:
        rows = _verdicts(reads)
    except EvidenceUnavailableError as exc:
        error = str(exc)
        rows = ()
    return ModelReadings(
        source=reading(stamp, error=error), rows=rows, proof=proof_answer(reads)
    )


# --- Cause of a failed job ---

type FailureCause = Literal[
    "draft_guard", "stale_draft_run", "test_result", "unclassified"
]


def failure_source(
    job: ModelRunJob,
    *,
    draft: bool | None,
    guard_names: Collection[str],
    facts: ModelRedFacts | None,
) -> tuple[FailureCause, str | None]:
    """Draft guards precede any test evidence. Missing outcomes stay unclassified."""
    if job.status != "completed" or job.conclusion != "failure":
        return "unclassified", None
    failures = [step for step in job.steps if step.conclusion == "failure"]
    if len(failures) != 1:
        return "unclassified", None
    step = failures[0]
    if (
        not step.name.strip()
        or step.status != "completed"
        or sum(item.number == step.number for item in job.steps) != 1
    ):
        return "unclassified", None
    if isinstance(guard_names, str) or not guard_names:
        return "unclassified", step.name
    if step.name in guard_names:
        if draft is None:
            return "unclassified", step.name
        return ("draft_guard" if draft else "stale_draft_run"), step.name
    if facts is not None and facts.proves_failure(job, step.name):
        return "test_result", step.name
    return "unclassified", step.name


# --- Checks of the record ---


def _failure(
    reads: ModelSourceReads, name: str, head: str, draft: bool, guards: tuple[str, ...]
) -> ModelFailingCheck:
    history = reads.history
    try:
        if history is None or history.head != head:
            raise EvidenceUnavailableError("history_unread")
        run, job = history.locate(name)
    except ValueError:
        return ModelFailingCheck(
            name=name,
            head=head,
            run=None,
            attempt=None,
            cause=RedCause.unclassified,
            cause_source=None,
            digest_kind=None,
            red_outcome=None,
        )
    evidence = reads.red_facts.value if reads.red_facts else None
    cause, step = failure_source(job, draft=draft, guard_names=guards, facts=evidence)
    fact = None
    if cause == "test_result" and evidence is not None:
        fact = next(r for r in evidence.records if r.job_id == job.id)
    return ModelFailingCheck(
        name=name,
        head=head,
        run=str(run.id),
        attempt=job.run_attempt,
        cause=RedCause(cause),
        cause_source=step,
        digest_kind=fact.digest_kind if fact else None,
        red_outcome=fact.outcome.value if fact and fact.outcome else None,
    )


def checks(
    reads: ModelSourceReads,
    subject: ModelIdentity,
    guards: tuple[str, ...],
) -> ModelChecks:
    ci, row = reads.checks.value, reads.projection.value
    head = subject.head_source_two.value
    if not ci or ci.overall == "unread" or not row or not head:
        raise EvidenceUnavailableError("rollup_unread")
    bound = head == subject.head_source_one.value == subject.head_after.value
    failures = tuple(
        _failure(reads, name, head, subject.draft, guards)
        for name in sorted(ci.failing_contexts)
    )
    whole = (
        bound
        and consistent_rollup(ci, row)
        and all(f.run is not None and f.attempt is not None for f in failures)
    )
    return ModelChecks(
        source=reading(reads.checks, ci.overall),
        read_whole=whole,
        total=ci.total,
        passed=ci.passed,
        failed=ci.failed,
        pending=ci.pending,
        projection_verdict=CheckVerdict(row.required_verdict.lower()),
        failing=failures,
    )


def standing_orders(
    reads: ModelSourceReads, repo: str, number: int
) -> ModelStandingOrders:
    """The orders of this change, in the record's order, revoked ones included."""
    everything = reads.standing_orders.value
    mine = None
    if everything is not None:
        mine = tuple(
            order
            for order in everything
            if order.repo == repo and order.number == number
        )
    return ModelStandingOrders(
        source=reading(reads.standing_orders, None if mine is None else str(len(mine))),
        orders=mine,
    )


# --- Record or named refusal ---


def capture(
    request: ModelRsdDeliveryEvidenceRequest,
    reads: ModelSourceReads,
    assemble: Callable[[ModelIdentity], ModelEvidenceRecord],
) -> ModelRsdDeliveryEvidenceResult:
    refusal = None
    record = None
    try:
        subject = identity(reads)
        if reads.checks.value is None or reads.checks.value.overall == "unread":
            raise EvidenceUnavailableError("rollup_unread")
        record = assemble(subject)
    except EvidenceUnavailableError as exc:
        refusal = EnumEvidenceRefusal(str(exc))
    return ModelRsdDeliveryEvidenceResult(
        repo=request.repo,
        number=request.number,
        correlation_id=request.correlation_id,
        sources=capture_sources(reads),
        record=record,
        refusal=refusal,
    )


# --- The handler ---


class HandlerRsdDeliveryEvidence:
    """One bracketed capture per request. Never advance the delivery state here."""

    def __init__(self, container: ModelONEXContainer) -> None:
        key: Any = ProtocolDeliveryPorts
        self._ports: ProtocolDeliveryPorts = container.get_service(key)

    def _policy(self) -> tuple[ModelPrStateReadPolicy, tuple[str, ...]]:
        try:
            policy = self._ports.pr_state_policy
            guards = self._ports.draft_guard_steps
        except Exception as exc:
            raise EvidenceUnavailableError("policy_unread") from exc
        if (
            not isinstance(policy, ModelPrStateReadPolicy)
            or not isinstance(guards, tuple)
            or not guards
            or any(
                not isinstance(step, str) or not step.strip() or step.strip() != step
                for step in guards
            )
            or len(guards) != len(set(guards))
        ):
            raise EvidenceUnavailableError("policy_unread")
        return policy, guards

    def handle(
        self, request: ModelRsdDeliveryEvidenceRequest
    ) -> ModelRsdDeliveryEvidenceResult:
        reads = collect(
            self._ports, request.repo, request.number, request.correlation_id
        )

        def assemble(subject: ModelIdentity) -> ModelEvidenceRecord:
            _, guards = self._policy()
            # No producer exists until the orchestrator publishes its first answer.
            # The closing timestamp bounds this observation. No ledger query can
            # establish the absence of prior repairs.
            history = ModelHistory(
                source=reading(reads.after, error="no_history_source"),
                previous_event_id=None,
                previous_state=None,
                repairs=None,
            )
            return ModelEvidenceRecord(
                repo=request.repo,
                number=request.number,
                identity=subject,
                people=people(reads),
                checks=checks(reads, subject, guards),
                readings=readings(reads),
                after_merge=unobserved_workers(),
                history=history,
                standing_orders=standing_orders(reads, request.repo, request.number),
            )

        return capture(request, reads, assemble)
