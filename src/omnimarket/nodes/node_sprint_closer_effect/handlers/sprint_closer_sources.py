# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the closer reads and writes: node_linear_ticket_write_effect (tickets, comments, state), dod_verify (checks), the floor_integration_rows projection (readings).

Each source is behind :class:`ProtocolSprintCloserSources` so the workflow test can run with a fake.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import hashlib
import itertools
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Protocol, cast

import yaml
from pydantic import ValidationError

from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.handlers.container.container_bus_record_reader import (
    bind_bus_record_reader,
)
from omnimarket.handlers.floor_projection.integration_rows import (
    newest_pass,
    read_integration_publications,
)
from omnimarket.handlers.floor_projection.snapshot_source import (
    OpenBus,
    ProtocolTopicEndReader,
)
from omnimarket.handlers.operating_limits import read_limits
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.closeout_scope_overlay import ModelCloseoutScopeOverlay
from omnimarket.models.criterion_reading import ModelCriterionReading
from omnimarket.models.criterion_reading.model_recorded_check_run import (
    ModelRecordedCheckRun,
    ModelRecordedRunAnswer,
)
from omnimarket.models.model_dod_verify_state import (
    PHASE_BOUND_MARKER,
    PHASE_TICKET_READ,
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
)
from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from omnimarket.models.readings_owed import ModelReadingsOwedList
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    merged_from_watcher,
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    read_watcher_state,
    watcher_state_path,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_scope_overlay import (
    load_scope_overlay,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_closeout import (
    CloseoutDecision,
    DoneVerdictStore,
    ProtocolCloseoutDecision,
    ProtocolCloseoutNode,
    VerifierReceipt,
    read_ticket_read_limits,
    write_state,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_decision import (
    FINGERPRINT_PREFIX,
    SprintCloserDecision,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_lab_reading import (
    containments_of,
    lab_reading_labels,
    merged_changes_of,
    merged_states_of,
    read_containments,
    read_criterion_readings,
    readings_owed,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_live_approval import (
    LiveWriteRefusedError,
    decide_live_write,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_recorded_run import (
    count_answered,
    read_recorded_run_settings,
    read_recorded_runs,
    record_topics,
    recorded_run_answers,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_requirements import (
    read_requirements,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_proof import (
    with_declared_sources,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    StrictApprovalReader,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckRetryCause,
    EnumCheckStatus,
    EnumCloserAction,
    EnumCloserVerdict,
    ModelChangeContainment,
    ModelCheckResult,
    ModelCloseoutRuling,
    ModelCloseReady,
    ModelCloseReport,
    ModelLiveApprovalReading,
    ModelLiveWriteDecision,
    ModelLiveWriteRequest,
    ModelMergedChange,
    ModelSprintCloserLimits,
    ModelSprintCloserPlan,
    ModelStrictApprovalReadRequest,
    ModelTicketChoice,
    ModelTicketChoiceRequest,
    ModelTicketDecision,
    ModelTicketEvidence,
    ModelTicketListRead,
    ModelTicketListReadRequest,
    ModelTicketOutcome,
    ModelTicketSelection,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.lab_pass_receipts import (
    build_runtime_receipts,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    TicketBusCallError,
    bus_ticket_call,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_done_writer import (
    ProtocolTicketWriteCall,
)
from omnimarket.occ_contract_pin import contract_pin_hashes, criteria_by_label

logger = logging.getLogger(__name__)

_CRITERION = re.compile(r"^\s*[-*]\s*\[( |x|X)\]\s*\**\s*(AC\d+)\b", re.MULTILINE)
_FP = re.compile(re.escape(FINGERPRINT_PREFIX) + r"([0-9a-f]{16})")


def parse_criteria(description: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """AC labels on checkbox lines, and those ticked. A label repeated in the text counts once."""
    labels: list[str] = []
    ticked: list[str] = []
    for mark, label in _CRITERION.findall(description or ""):
        if label not in labels:
            labels.append(label)
        if mark.lower() == "x" and label not in ticked:
            ticked.append(label)
    return tuple(labels), tuple(ticked)


def last_fingerprint(comment_bodies: list[str]) -> str | None:
    """The newest closer fingerprint among the comments (newest first)."""
    for body in comment_bodies:
        m = _FP.search(body or "")
        if m:
            return m.group(1)
    return None


_TICKET_READ_BOUND_MARKER = f"{PHASE_BOUND_MARKER} phase={PHASE_TICKET_READ} "


def _retry_cause(item: Mapping[str, object]) -> EnumCheckRetryCause | None:
    """Why an unrun check is worth another read: its clone was behind, or the ticket read ran past its bound."""
    if item.get("status") != EnumEvidenceCheckStatus.SKIPPED:
        return None
    cause = item.get("unverifiable_cause")
    if cause == EnumEvidenceUnverifiableCause.PRODUCT_CLONE_STALE:
        return EnumCheckRetryCause.PRODUCT_CLONE_BEHIND
    if cause == EnumEvidenceUnverifiableCause.GATE_PHASE_BOUND_EXCEEDED and str(
        item.get("message") or ""
    ).startswith(_TICKET_READ_BOUND_MARKER):
        return EnumCheckRetryCause.TICKET_READ_UNANSWERED
    return None


def only_retryable_unrun(checks: Sequence[ModelCheckResult]) -> bool:
    """True when a check is unrun, every unrun check has a retry cause, and no check failed."""
    unrun = [c for c in checks if c.status is EnumCheckStatus.NOT_RUN]
    return (
        bool(unrun)
        and all(c.retry_cause is not None for c in unrun)
        and not any(c.status is EnumCheckStatus.FAIL for c in checks)
    )


def _contract_revision(
    item: Mapping[str, object], state: Mapping[str, object]
) -> tuple[str, str] | None:
    """Where the words of a lab check were read; None when the state names no one contract for it."""
    repository = str(state.get("contract_repository") or "").rpartition("/")[2]
    commit = str(state.get("contract_commit_sha") or "")
    # dod_verify names a check "<repo>:<id>" when a ticket's contracts come from several repositories.
    named, several, _ = str(item.get("evidence_id") or "").partition(":")
    if not item.get("lab_commands") or not repository or not commit:
        return None
    return (repository, commit) if not several or named == repository else None


def _check_repositories(
    item: Mapping[str, object], state: Mapping[str, object]
) -> tuple[str, ...]:
    """The repositories a check ran in: its product clones, else the repository whose clone held the contract."""
    clones = item.get("product_clones")
    roots = [
        str(c.get("repo_root") or "")
        for c in (clones if isinstance(clones, list) else [])
        if isinstance(c, Mapping)
    ] or [str(state.get("contract_repository") or "")]
    return tuple(dict.fromkeys(r.rstrip("/").split("/")[-1] for r in roots if r))


class DodReading(tuple[str | None, str | None, tuple[ModelCheckResult, ...]]):
    """(contract ref, contract error, checks) of one dod_verify run, and why that run could not read the ticket."""

    unread_reason: str | None

    def __new__(
        cls,
        contract_ref: str | None,
        contract_error: str | None,
        checks: tuple[ModelCheckResult, ...],
        unread_reason: str | None = None,
    ) -> DodReading:
        reading = super().__new__(cls, (contract_ref, contract_error, checks))
        reading.unread_reason = unread_reason
        return reading


def _state_unread_reason(state: Mapping[str, object]) -> str | None:
    """Why dod_verify says it could not read the ticket: a check's cause, else the run's."""
    raw = state.get("checks")
    # OMN-28340: a gate that read no bounds ran no check, so the ticket was not judged.
    for item in raw if isinstance(raw, list) else []:
        if (
            isinstance(item, Mapping)
            and item.get("unverifiable_cause")
            == EnumEvidenceUnverifiableCause.GATE_BOUNDS_UNREAD
        ):
            return str(item.get("message") or "the gate's bounds were not read")[:300]
    for item in raw if isinstance(raw, list) else []:
        if (
            isinstance(item, Mapping)
            and item.get("status") == EnumEvidenceCheckStatus.SKIPPED
            and item.get("unverifiable_cause")
            == EnumEvidenceUnverifiableCause.TICKET_UNAVAILABLE
        ):
            detail = " ".join(str(item.get("message") or "").split())[:300]
            return f"dod_verify could not read the ticket: {detail}"
    if state.get("unresolved_cause") == EnumDodVerifyUnresolvedCause.TICKET_UNAVAILABLE:
        return "dod_verify could not read the ticket: run cause ticket_unavailable"
    return None


def _unread_reason(reading: tuple[object, ...]) -> str | None:
    """Why a reading that is final leaves the ticket unread; a ticket read still past its limit is one."""
    reason = getattr(reading, "unread_reason", None)
    if reason:
        return str(reason)
    for check in cast("tuple[ModelCheckResult, ...]", reading[2]):
        if check.retry_cause is EnumCheckRetryCause.TICKET_READ_UNANSWERED:
            return f"dod_verify could not read the ticket: {check.detail}"
    return None


def map_dod_checks(state: dict[str, object]) -> DodReading:
    """dod_verify's state JSON -> (contract ref, contract error, checks). verified is a pass, failed a fail."""
    raw = state.get("checks")
    checks: list[ModelCheckResult] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        status = str(item.get("status", ""))
        mapped = {"verified": EnumCheckStatus.PASS, "failed": EnumCheckStatus.FAIL}.get(
            status, EnumCheckStatus.NOT_RUN
        )
        detail = " ".join(str(item.get("message") or "").split())[:300]
        binds = item.get("binds_ac")
        # A draft binding is a proposal nobody accepted, so the check is not bound to that criterion.
        drafts = item.get("draft_binds_ac")
        proposed = {str(d) for d in drafts} if isinstance(drafts, list) else set()
        commands = item.get("test_commands")
        checks.append(
            ModelCheckResult(
                evidence_id=str(item.get("evidence_id", "")),
                status=mapped,
                binds=tuple(str(b) for b in binds if str(b) not in proposed)
                if isinstance(binds, list)
                else (),
                detail="" if mapped is EnumCheckStatus.PASS else detail,
                retry_cause=_retry_cause(item),
                proof_class=str(item.get("proof_class") or ""),
                test_commands=tuple(str(c) for c in commands)
                if isinstance(commands, list)
                else (),
                repositories=_check_repositories(item, state),
                lab_commands=tuple(str(c) for c in item.get("lab_commands") or ()),
                record_labels=tuple(str(b) for b in binds)
                if item.get("lab_commands") and isinstance(binds, list)
                else (),
                contract_revision=_contract_revision(item, state),
            )
        )
    if checks and all(c.evidence_id == "contract" for c in checks):
        # dod_verify found no contract to run: its checks are absent, not failing.
        return DodReading(
            None,
            checks[0].detail or "dod_verify found no contract",
            (),
            _state_unread_reason(state),
        )
    repo = state.get("contract_repository")
    sha = str(state.get("contract_commit_sha") or "")[:12]
    path = state.get("contract_repo_path")
    ref = f"{repo}@{sha}:{path}" if repo else None
    return DodReading(ref, None, tuple(checks), _state_unread_reason(state))


def read_seen_running(
    ticket_id: str, publications: Sequence[bytes] | None
) -> tuple[str, ...]:
    """Rows of the newest integration pass that read ``running`` and whose title names the ticket.

    The publications are what the floor_integration_rows snapshot topic holds, read from the bus; with none read the
    closer sees no readings and leaves tickets open. No ledger file or host-declared reader feeds this.
    """
    newest = newest_pass(publications or ())
    if newest is None:
        return ()
    pattern = re.compile(rf"\b{re.escape(ticket_id)}\b(?!\d)")
    return tuple(
        f"integration row {row.get('key')}"
        for row in newest.rows
        if row.get("state") == "running" and pattern.search(str(row.get("title", "")))
    )


def _error_name(exc: BaseException) -> str:
    """The error class, and its root cause's: the bus wraps a broker refusal in a connection error."""
    root = exc
    while root.__cause__ is not None:
        root = root.__cause__
    name = type(exc).__name__
    return name if root is exc else f"{name}: {type(root).__name__}"


LIMITS_RECORD = "sprint_closer_limits"


def read_closer_limits(*, own_reader: bool = False) -> ModelSprintCloserRunLimits:
    """The closer's limits; :class:`LimitsUnreadError` names what was not read.

    ``own_reader`` reads the store now, as a run's start does (OMN-28660); without it the process's earlier read answers.
    """
    return read_limits(LIMITS_RECORD, ModelSprintCloserRunLimits, own_reader=own_reader)


class ProtocolTicketListRead(Protocol):
    """The handler that reads the hourly ticket list."""

    def handle(self, request: ModelTicketListReadRequest) -> ModelTicketListRead: ...


class ProtocolTicketChoice(Protocol):
    """The handler that chooses a run's tickets from the list."""

    def handle(self, request: ModelTicketChoiceRequest) -> ModelTicketChoice: ...


class ProtocolSprintCloserSources(Protocol):
    publish_max_attempts: int

    def ticket_read_limits(self) -> ModelSprintCloserLimits: ...
    def start_run(self, *, own_reader: bool = False) -> ModelSprintCloserRunLimits: ...

    def list_tickets(self, plan: ModelSprintCloserPlan) -> ModelTicketSelection: ...

    def run_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome: ...

    def publish_readings_owed(self, owed: ModelReadingsOwedList) -> None:
        """Put one finished run's list of owed readings on the bus; raise when it cannot."""


NODE_ID = "node_linear_ticket_write_effect"
CLOSED_STATES = frozenset({"Done", "Canceled", "Cancelled", "Duplicate"})
STATE_FILE = "closer-comments.json"
# One key, so a reader of the topic's newest record per key holds the newest run's list.
READINGS_OWED_KEY = b"sprint-closer-readings-owed"
READINGS_OWED_HELD_BY_DRY_RUN = "a dry run sends no list of owed readings"
READ_ORDER_FILE = "closer-read-order.json"
UNREAD_FILE = "closer-read-unread.json"
# A dry run's own two files, beside the live ones; neither kind of run reads or writes the other's.
DRY_READ_ORDER_FILE = "closer-read-order.dry-run.json"
DRY_UNREAD_FILE = "closer-read-unread.dry-run.json"


@dataclass
class TicketReadOrder:
    """Which tickets were read longest ago, so a run that stops at its budget is followed by one that starts there.

    Each ticket read takes the next number. A ticket marked unread comes first, the one tried longest ago ahead; then a
    ticket with no number (never read); then the lowest numbers, so every ticket the last run did not reach is read
    before any ticket it did read.
    """

    state_dir: Path
    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False
    )
    read_file: str = READ_ORDER_FILE
    unread_file: str = UNREAD_FILE

    def _stored(self, name: str) -> dict[str, int]:
        """One of this order's files: a ticket and its number. A file that does not read is refused by its name."""
        path = self.state_dir / name
        try:
            stored: dict[str, int] = json.loads(
                path.read_text(encoding="utf-8") if path.is_file() else "{}"
            )
        except ValueError as exc:
            raise RuntimeError(name, exc) from exc
        return stored

    def numbers(self) -> dict[str, int]:
        """The number to sort each ticket by: an unread one below zero, so it precedes a ticket with no number (zero)."""
        numbers = self._stored(self.read_file)
        unread = self._stored(self.unread_file)
        above = max(numbers.values(), default=0) + 1
        return numbers | {i: numbers.get(i, 0) - above for i in unread}

    def mark_unread(self, ticket_id: str) -> None:
        with self._lock:
            unread = self._stored(self.unread_file)
            unread[ticket_id] = self._stored(self.read_file).get(ticket_id, 0)
            write_state(self.state_dir / self.unread_file, unread)

    def mark_read(self, ticket_id: str) -> None:
        with self._lock:
            unread = self._stored(self.unread_file)
            if unread.pop(ticket_id, None) is not None:
                write_state(self.state_dir / self.unread_file, unread)

    def mark(self, ticket_id: str) -> None:
        with self._lock:
            numbers = self._stored(self.read_file)
            numbers[ticket_id] = max(numbers.values(), default=0) + 1
            write_state(self.state_dir / self.read_file, numbers)


class ProtocolCriterionReadings(Protocol):
    """The publications of lab readings, as ``integration_rows`` hands over integration rows."""

    def __call__(self, window_s: float) -> Sequence[bytes]: ...


class ProtocolNodeRunner(Protocol):
    def __call__(self, payload: dict[str, object]) -> dict[str, object]: ...


@dataclass(frozen=True)
class LinearIssue:
    """One ticket as the write node's read answers it, plus the closer's own last comment body."""

    identifier: str
    title: str
    description: str
    state: str
    assignee: str | None
    comment_bodies: tuple[str, ...] = ()
    child_count: int | None = (
        None  # None where the write node's read does not answer it
    )
    # The parts of the read the closeout decision is asked about; None where the answer was not a ticket read.
    read: ModelCreateTicketResult | None = None

    @property
    def closed(self) -> bool:
        return self.state in CLOSED_STATES


# The fields of the write node's read the closeout facts are made from; each one absent stays unread.
_FACT_FIELDS = (
    "status",
    "children",
    "attachment_urls",
    "description_body",
    "state_history_read",
    "state_history",
    "writer_id",
    # What a Done may be judged on, from this same read; left out where a part was not read.
    "judged",
)


def _ticket_facts(out: Mapping[str, object]) -> ModelCreateTicketResult | None:
    try:
        return ModelCreateTicketResult.model_validate(
            {name: out[name] for name in _FACT_FIELDS if name in out}
        )
    except ValidationError:
        return None


class TicketDoneUnconfirmedError(RuntimeError):
    """The write node could not confirm a Done it wrote; the message carries its finding codes."""


@dataclass
class BusTicketCall:
    """Sends each Linear request to node_linear_ticket_write_effect over the event bus and returns its result.

    The request rides the node's contract command topic and the call waits for the one terminal event that names it
    (the scheduled closer's ``bus_ticket_call``, the transport ``onex ticket`` uses). The node runs inside the runtime
    that hosts it and resolves its own secrets: this process holds no store identity, no Linear key and no in-process
    copy of the node. A failed terminal raises with the node's reason and finding codes, never a Linear error text; a
    missing terminal or an unopenable bus raises too, as an unknown outcome to read before retrying. A transition
    that ends with no terminal is reported and sent once more under the same idempotency key (OMN-26927): the node
    runs the done gate inside the write, so it answers the second send from the first run's record.

    This is the one way the closer reaches the ticket system, so the stored approval is read here, before every send
    that is not a read (OMN-28496). A refused write raises ``LiveWriteRefusedError`` and nothing is sent.
    """

    bus_lane: str = "dev"
    lane: str = "sprint-closer-workflow"
    # The stored ticket call time; None until a run has read it.
    timeout_seconds: float | None = None
    call: ProtocolTicketWriteCall | None = None
    # Reads the stored approval; asked anew for every write, never below a revision it has seen.
    approval: Callable[[], ModelLiveApprovalReading] = field(
        default_factory=StrictApprovalReader
    )
    # True in the closer as it runs: this caller then sends no write at all, only the claim's dispatch does
    # (OMN-28562).
    claim_required: bool = False

    def _write_decision(
        self, request: ModelTicketWriteRequest
    ) -> ModelLiveWriteDecision | None:
        """The decision on a write read from the store now; None for a request that only reads."""
        if request.operation.value in ("read", "list_open"):
            return None
        return decide_live_write(
            ModelLiveWriteRequest(
                dry_run=False,
                ticket_id=request.ticket_id or "",
                # With no claim the write is refused whatever the approval says, so none is read for it.
                approval=None if self.claim_required else self.approval(),
                claim_required=self.claim_required,
            )
        )

    def publisher(self) -> ProtocolTicketWriteCall:
        if self.call is not None:
            return self.call
        if not self.bus_lane:
            raise RuntimeError(LANE_UNSET)
        if self.timeout_seconds is None:
            raise RuntimeError(f"the ticket call time of {LIMITS_RECORD} was not read")
        return bus_ticket_call(bus_lane=self.bus_lane, timeout_s=self.timeout_seconds)

    def __call__(self, payload: dict[str, object]) -> dict[str, object]:
        request = ModelTicketWriteRequest.model_validate(
            {
                **payload,
                "correlation_id": uuid.uuid4(),
                "requested_by_lane": self.lane,
            }
        )
        decision = self._write_decision(request)
        if decision is not None and not decision.write:
            raise LiveWriteRefusedError(decision)
        try:
            try:
                terminal = self.publisher()(request)
            except TicketBusCallError as exc:
                # The bus call chains a TimeoutError when the request went out and nothing answered.
                if request.operation.value != "transition" or not isinstance(
                    exc.__cause__, TimeoutError
                ):
                    raise
                # A second send is a write too. Refused, it is not sent, and the first send's outcome stays unknown.
                again = self._write_decision(request)
                if again is not None and not again.write:
                    logger.warning("%s: not sent again", again.detail)
                    raise
                logger.warning(
                    "%s transition: no_terminal, retrying once", request.ticket_id
                )
                terminal = self.publisher()(
                    request.model_copy(update={"correlation_id": uuid.uuid4()})
                )
        except TicketBusCallError as exc:
            silent = "no_terminal; " if isinstance(exc.__cause__, TimeoutError) else ""
            raise RuntimeError(
                f"{NODE_ID} {payload.get('operation')}: {exc} ({silent}unknown outcome; read before retrying)"
            ) from None
        body = cast(dict[str, object], terminal.payload)
        if terminal.failed or body.get("outcome") != "completed":
            codes = cast(list[object], body.get("finding_codes") or [])
            unconfirmed = any(str(c).startswith("done_unconfirmed") for c in codes)
            error = TicketDoneUnconfirmedError if unconfirmed else RuntimeError
            raise error(
                f"{NODE_ID} {payload.get('operation')} failed: {body.get('reason')} "
                f"{body.get('finding_codes')}"
            )
        return cast(dict[str, object], body["result"])


# The one variable a command reads its bus lane from. It has no default (OMN-28562).
BUS_LANE_ENV = "ONEX_SPRINT_CLOSER_BUS_LANE"
LANE_UNSET = f"the bus lane was not read: {BUS_LANE_ENV} is unset or empty"
# A live run that no claim started: nothing of any ticket is read for it.
LIVE_RUN_WITHOUT_CLAIM = (
    "no claim: a live close is close-once, one ticket under one claim"
)


def closer_ticket_call(
    bus_lane: str, approval: Callable[[], ModelLiveApprovalReading] | None = None
) -> BusTicketCall:
    """The one construction of the ticket call the closer runs with: it sends no write without a claim."""
    return BusTicketCall(
        bus_lane=bus_lane,
        approval=approval or StrictApprovalReader(bus_lane=bus_lane),
        claim_required=True,
    )


def ticket_payload(
    operation: str, ticket_id: str, **fields: object
) -> dict[str, object]:
    """One ticket write node request, with the key a repeated delivery of it is known by."""
    digest = hashlib.sha256(
        json.dumps(fields, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "operation": operation,
        "ticket_id": ticket_id,
        "idempotency_key": f"{ticket_id}:{operation}:{digest}",
        **fields,
    }


# The marker of one state directory: a verdict recorded elsewhere is not the one the worker reads.
VERDICT_HOME_FILE = "verdict_home_id"


def verdict_home_id(state_dir: Path) -> str:
    """The id of ``state_dir``, made once; the link is atomic, so no reader sees a half written one."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / VERDICT_HOME_FILE
    if not path.exists():
        made = state_dir / f".{VERDICT_HOME_FILE}.{uuid.uuid4().hex}"
        made.write_text(uuid.uuid4().hex, encoding="utf-8")
        with contextlib.suppress(FileExistsError):
            os.link(made, path)
        made.unlink()
    return path.read_text(encoding="utf-8")


@dataclass
class LinearTicketNode:
    """Every Linear read and write of the closer, as a request to node_linear_ticket_write_effect.

    The node answers state, title, description and assignee; it has no comment history, so the closer keeps the body
    of its own last comment per ticket in ``state_dir`` and the fingerprint rule reads that.
    """

    run: ProtocolNodeRunner
    state_dir: Path
    # A batch's tickets comment at once, and they share one file.
    _lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False
    )

    def _request(
        self, operation: str, ticket_id: str, **fields: object
    ) -> dict[str, object]:
        return self.run(ticket_payload(operation, ticket_id, **fields))

    def _comments(self) -> dict[str, str]:
        path = self.state_dir / STATE_FILE
        if not path.is_file():
            return {}
        return cast(dict[str, str], json.loads(path.read_text(encoding="utf-8")))

    def read_issue(self, ticket_id: str) -> LinearIssue:
        out = self._request("read", ticket_id, judging=True)
        last = self._comments().get(ticket_id)
        return LinearIssue(
            identifier=str(out["ticket_id"]),
            title=str(out.get("title") or ""),
            description=str(out.get("description_body") or ""),
            state=str(out.get("ticket_status") or ""),
            assignee=str(out["assignee"]) if out.get("assignee") else None,
            comment_bodies=(last,) if last else (),
            child_count=(
                int(str(out["child_count"]))
                if out.get("child_count") is not None
                else None
            ),
            read=_ticket_facts(out),
        )

    def comment(self, ticket_id: str, body: str) -> None:
        self._request("comment", ticket_id, body=body)
        with self._lock:
            comments = self._comments()
            comments[ticket_id] = body
            write_state(self.state_dir / STATE_FILE, comments)

    def set_done(
        self, ticket_id: str, judged: ModelExpectedTicket | None = None
    ) -> None:
        """Send Done with the evidence it was judged on; with none, send nothing."""
        if judged is None:
            raise RuntimeError(f"{ticket_id}: set Done not sent, evidence not read")
        self._request(
            "transition",
            ticket_id,
            state="Done",
            expected=judged.model_dump(mode="json"),
        )


@dataclass
class DodVerifyCall:
    """Runs node_dod_verify as a process, first from the registry root, then from the contract's own clone."""

    home_root: Path
    python: str = sys.executable
    extra_pythonpath: str | None = None
    # The stored verification time; None until a run has read it.
    timeout_seconds: int | None = None
    # Contract-declared settings handed to the dod_verify process over this process's environment.
    child_env: Mapping[str, str] | None = None
    # A lab check is answered from its recorded run, so the verifier is told to start none.
    lab_checks_by_record: bool = False
    # time.monotonic() by which every process of this run must have ended; None: only timeout_seconds bounds each.
    deadline: float | None = None
    # The verifier's state document behind the newest reading that had checks, by ticket.
    states: dict[str, dict[str, object]] = field(default_factory=dict)

    def verdict_state(self, ticket_id: str) -> dict[str, object] | None:
        """The state document the closeout decision reads its counters from."""
        return self.states.get(ticket_id)

    def _run(
        self, ticket_id: str, cwd: Path
    ) -> tuple[int, dict[str, object] | None, str]:
        if self.timeout_seconds is None:
            raise RuntimeError(f"the verification time of {LIMITS_RECORD} was not read")
        env = dict(os.environ)
        # The hosted verifier refuses without the overlay's DOD_VERIFY_START_BUDGET_S
        # (no default); this copy of the runtime's environment carries it to the child.
        if self.extra_pythonpath:
            env["PYTHONPATH"] = self.extra_pythonpath
        env.update(self.child_env or {})
        proc = subprocess.run(
            [
                self.python,
                "-m",
                "omnimarket.nodes.node_dod_verify",
                "--ticket-id",
                ticket_id,
                "--execution-audience",
                "local_done_gate",
                "--dry-run",
                *(["--lab-checks-by-record"] if self.lab_checks_by_record else []),
            ],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds
            if self.deadline is None
            else max(1.0, min(self.timeout_seconds, self.deadline - time.monotonic())),
            check=False,
        )
        try:
            state = cast(dict[str, object], json.loads(proc.stdout))
        except json.JSONDecodeError:
            state = None
        return (
            proc.returncode,
            state,
            (proc.stderr or "").strip().splitlines()[-1:][0]
            if proc.stderr.strip()
            else "",
        )

    def run(
        self, ticket_id: str, deadline: float | None = None
    ) -> tuple[str | None, str | None, tuple[ModelCheckResult, ...]]:
        if deadline is not None:
            return replace(self, deadline=deadline).run(ticket_id)
        try:
            rc, state, err = self._run(ticket_id, self.home_root)
        except subprocess.TimeoutExpired:
            return None, f"dod_verify timed out after {self.timeout_seconds}s", ()
        if state is None:
            return None, (err or f"dod_verify exited {rc} with no result")[:300], ()
        repo = str(state.get("contract_repository") or "")
        clone = self.home_root / repo.split("/")[-1] if repo else None
        if clone is not None and clone.is_dir():
            try:
                _rc2, state2, _ = self._run(ticket_id, clone)
            except subprocess.TimeoutExpired:
                return (
                    None,
                    f"dod_verify timed out after {self.timeout_seconds}s in {clone.name}",
                    (),
                )
            if state2 is not None:
                state = state2
        reading = map_dod_checks(state)
        if reading[2]:
            self.states[ticket_id] = state
        return reading


@dataclass
class LiveSprintCloserSources:
    """The production sources: Linear for tickets and writes, dod_verify for checks, the integration projection for readings."""

    linear: LinearTicketNode
    dod: DodVerifyCall
    # Reads what the floor_integration_rows snapshot topic holds; None where the host declares no projection read.
    # Each of the three projection reads is given the read time of the activity that asks (OMN-28660).
    integration_rows: Callable[[float], Sequence[bytes]] | None = None
    # Reads the receipts lab hosts published and the requests they answer; None: no source of records is declared.
    recorded_runs: Callable[[float], tuple[Sequence[bytes], Sequence[bytes]]] | None = (
        None
    )
    # Reads the stored lab readings; None: no source of readings is declared.
    criterion_readings: ProtocolCriterionReadings | None = None
    # Puts a finished run's list of owed readings on the bus; None: no publisher is declared.
    readings_owed_publisher: Callable[[ModelReadingsOwedList], None] | None = None
    # The current PR watcher state, None when it cannot be read as current; None reader: the PR facts stay unread.
    pr_state: Callable[[], Mapping[str, object] | None] | None = None
    overlay: ModelCloseoutScopeOverlay | None = None
    # The hourly ticket list: its folder and the two handlers that read and choose from it. Unwired, no ticket is read.
    ticket_list_dir: str | None = None
    ticket_list: ProtocolTicketListRead | None = None
    ticket_choice: ProtocolTicketChoice | None = None
    # None: tickets are read in the order of their ids.
    read_order: TicketReadOrder | None = None
    # Asked before any Done; None: nothing answers, so no ticket is set Done.
    closeout: ProtocolCloseoutDecision | None = None
    publish_max_attempts: int = field(
        default_factory=lambda: int(
            str(_declared_closer_setting("readings_owed_publish_max_attempts"))
        )
    )
    # The stored time limits of a ticket read, read when asked; a value not stored refuses.
    ticket_read_limits: Callable[[], ModelSprintCloserLimits] = read_ticket_read_limits
    # Reads the stored limits, never at construction; True asks for a reader of its own.
    limits_reader: Callable[[bool], ModelSprintCloserRunLimits] = field(
        default=lambda own_reader: read_closer_limits(own_reader=own_reader)
    )
    # In the shared sources: the limits of the latest started run, read by the worker's slot width only. In an
    # activity's copy: the limits that activity enforces. None until read.
    limits: ModelSprintCloserRunLimits | None = None
    # The bus lane the command read; empty when the variable is unset or blank.
    bus_lane: str = ""
    # Orders run starts, so the one that began last holds ``limits`` whatever order their reads end in.
    _start_lock: threading.Lock = field(
        default_factory=threading.Lock, repr=False, compare=False
    )
    _starts: Iterator[int] = field(
        default_factory=itertools.count, repr=False, compare=False
    )
    _published_start: int | None = field(default=None, repr=False, compare=False)

    def start_run(self, *, own_reader: bool = False) -> ModelSprintCloserRunLimits:
        """A run's start: read the limits and publish them; raises before anything is read of a ticket.

        No verifier, ticket call or projection reader is changed: each activity enforces the limits of its own plan.
        """
        with self._start_lock:
            start = next(self._starts)
        limits = self.limits_reader(own_reader)
        with self._start_lock:
            if self._published_start is None or start > self._published_start:
                self._published_start, self.limits = start, limits
        return limits

    def _for_activity(
        self, limits: ModelSprintCloserRunLimits
    ) -> LiveSprintCloserSources:
        """A copy of these sources that enforces ``limits``; a run that starts meanwhile changes nothing of it.

        The copy's verifier keeps its own verdict states; its ticket calls share the comment file's lock.
        """
        # Shallow copies: every collaborator a field does not name here stays the one the shared sources hold.
        mine = copy.copy(self)
        mine.limits = limits
        if isinstance(self.dod, DodVerifyCall):
            dod = mine.dod = copy.copy(self.dod)
            dod.timeout_seconds = limits.verify_timeout_s
            dod.child_env = {
                **(dod.child_env or {}),
                "DOD_VERIFY_CHECK_TIMEOUT_S": str(limits.check_timeout_s),
            }
            dod.states = {}
        run = getattr(self.linear, "run", None)
        if isinstance(run, BusTicketCall):
            linear = mine.linear = copy.copy(self.linear)
            linear.run = replace(run, timeout_seconds=limits.ticket_call_timeout_s)
        return mine

    def _pr_facts(
        self, ticket_id: str, state: Mapping[str, object] | None
    ) -> tuple[tuple[str, ...] | None, tuple[str, ...]]:
        """The merged and open PRs naming the ticket; merged is None when the watcher state was not read."""
        if state is None or self.overlay is None:
            return None, ()
        merged = merged_from_watcher(state).get(ticket_id, [])
        opened = open_prs(state, self.overlay).get(ticket_id, [])
        return tuple(sorted(set(merged))), tuple(sorted(set(opened)))

    def _rows(self, ticket_id: str) -> tuple[Sequence[bytes] | None, str | None]:
        """The projection's publications, or why they could not be read; a refused read never fails the ticket."""
        if self.integration_rows is None:
            return None, None
        assert self.limits is not None  # an activity's copy holds them
        try:
            return self.integration_rows(self.limits.projection_read_timeout_s), None
        except Exception as exc:
            logger.warning(
                "%s: integration rows unreadable: %s: %s",
                ticket_id,
                type(exc).__name__,
                exc,
            )
            return None, _error_name(exc)

    def _lab_facts(
        self, ticket_id: str, merged_prs: tuple[str, ...] | None
    ) -> tuple[
        tuple[ModelCriterionReading, ...] | None,
        str | None,
        tuple[ModelMergedChange, ...] | None,
        tuple[ModelChangeContainment, ...],
    ]:
        """The ticket's readings or why they were not read, its merged changes and what each revision contains."""
        readings: tuple[ModelCriterionReading, ...] | None = None
        error: str | None = None
        if self.criterion_readings is not None:
            assert self.limits is not None
            try:
                readings = read_criterion_readings(
                    ticket_id,
                    self.criterion_readings(self.limits.projection_read_timeout_s),
                )
            except Exception as exc:
                logger.warning(
                    "%s: lab readings unreadable: %s: %s",
                    ticket_id,
                    type(exc).__name__,
                    exc,
                )
                error = _error_name(exc)
        # The registry root the closeout decision reads merges under; unread without it.
        home = cast("Path | None", getattr(self.closeout, "home_root", None))
        changes = merged_changes_of(ticket_id, merged_prs, home, self.overlay)
        contains = read_containments(readings or (), changes or (), home, self.overlay)
        return readings, error, changes, contains

    def _recorded_facts(
        self,
        ticket_id: str,
        checks: Sequence[ModelCheckResult],
        merged_prs: tuple[str, ...] | None,
    ) -> tuple[ModelRecordedRunAnswer, ...]:
        """One answer per lab check of the ticket; empty when it has none."""
        if not any(c.lab_commands for c in checks):
            return ()
        runs: tuple[ModelRecordedCheckRun, ...] = ()
        error: str | None = None
        if self.recorded_runs is None:
            error = "no source of records is declared"
        else:
            assert self.limits is not None
            try:
                runs = read_recorded_runs(
                    ticket_id,
                    checks,
                    *self.recorded_runs(self.limits.projection_read_timeout_s),
                )
            except Exception as exc:
                logger.warning(
                    "%s: recorded runs unreadable: %s: %s",
                    ticket_id,
                    type(exc).__name__,
                    exc,
                )
                error = _error_name(exc)
        home = cast("Path | None", getattr(self.closeout, "home_root", None))
        changes = merged_changes_of(ticket_id, merged_prs, home, self.overlay)
        states = merged_states_of(
            [
                *((r.repository, r.revision) for r in runs),
                *(c.contract_revision for c in checks if c.contract_revision),
            ],
            changes or (),
            home,
            self.overlay,
        )
        containments = containments_of(
            [(s.repository, s.commit) for s in states if s.commit],
            changes or (),
            home,
            self.overlay,
        )
        settings, limit_error = read_recorded_run_settings()
        return recorded_run_answers(
            ticket_id=ticket_id,
            checks=checks,
            runs=runs,
            records_error=error,
            changes=changes,
            containments=containments,
            settings=settings,
            limit_error=limit_error,
            merged_states=states,
            now=datetime.now(UTC),
        )

    def publish_readings_owed(self, owed: ModelReadingsOwedList) -> None:
        if self.readings_owed_publisher is None:
            raise RuntimeError("no publisher of the owed readings list is declared")
        self.readings_owed_publisher(owed)

    def list_tickets(self, plan: ModelSprintCloserPlan) -> ModelTicketSelection:
        # A plan with no limits reads the process's earlier answer: it is not a run's start, and unread limits refuse here.
        if plan.limits is None:
            self.limits_reader(False)
        # A caller that writes only under a claim reads no ticket for a live run that holds none (OMN-28562).
        # A stand-in ticket node has no caller to ask; the closer's own always has one.
        caller = getattr(self.linear, "run", None)
        if (
            not plan.dry_run
            and plan.claim is None
            and isinstance(caller, BusTicketCall)
            and caller.claim_required
        ):
            return ModelTicketSelection(list_unread=LIVE_RUN_WITHOUT_CLAIM)
        if plan.ticket_ids:
            return ModelTicketSelection(ticket_ids=plan.ticket_ids)
        if (
            self.ticket_list is None
            or self.ticket_choice is None
            or self.ticket_list_dir is None
        ):
            return ModelTicketSelection(list_unread="no ticket list is wired")
        read = self.ticket_list.handle(
            ModelTicketListReadRequest(folder=self.ticket_list_dir)
        )
        if read.snapshot is None:
            return ModelTicketSelection(list_unread=read.unread)
        choice = self.ticket_choice.handle(
            ModelTicketChoiceRequest(
                snapshot=read.snapshot,
                read_numbers=order.numbers()
                if (order := self._run_order(plan))
                else {},
            )
        )
        return ModelTicketSelection(
            ticket_ids=choice.ticket_ids,
            listed=choice.listed,
            left_out=choice.left_out,
            list_read_at=read.written_at,
        )

    def _read_checks(
        self, plan: ModelSprintCloserPlan, ticket_id: str, started: float
    ) -> tuple[tuple[str | None, str | None, tuple[ModelCheckResult, ...]], bool]:
        """The ticket's dod_verify reading, and whether a wait passed; read again while only checks that can run later are unrun.

        A new read starts only when the wait and a read as long as the longest so far end inside the activity limit,
        and its processes are cut at that limit. A new read that returns no check keeps the earlier reading, so the
        ticket is left naming why its checks did not run.
        """
        limits = self.limits
        assert limits is not None  # run_ticket reads them first
        deadline = (
            started + plan.activity_timeout_seconds - limits.unrun_write_reserve_s
        )
        before = time.monotonic()
        reading = self.dod.run(ticket_id)
        longest = time.monotonic() - before
        waited = False
        for attempt in range(2, limits.unrun_max_tries + 1):
            if not only_retryable_unrun(reading[2]):
                break
            if time.monotonic() + limits.unrun_retry_wait_s + longest > deadline:
                break
            logger.info(
                "%s: checks unrun for a passing cause; read %d of %d after %ds",
                ticket_id,
                attempt,
                limits.unrun_max_tries,
                limits.unrun_retry_wait_s,
            )
            time.sleep(limits.unrun_retry_wait_s)
            waited = True
            before = time.monotonic()
            again = self.dod.run(ticket_id, deadline=deadline)
            longest = max(longest, time.monotonic() - before)
            if not again[2] and not getattr(again, "unread_reason", None):
                continue
            reading = again
        return reading, waited

    def _ask_closeout(
        self,
        issue: LinearIssue,
        ticket_id: str,
        criteria: tuple[str, ...],
        watcher: Mapping[str, object] | None,
        answered: tuple[str, ...],
        recorded: tuple[ModelRecordedRunAnswer, ...],
    ) -> ModelCloseoutRuling:
        if self.closeout is None:
            return ModelCloseoutRuling(
                may_close=False,
                missing=("closeout decision: no decision node is wired to the closer",),
            )
        state_of = getattr(self.dod, "verdict_state", None)
        return self.closeout.ask(
            ticket_id=ticket_id,
            read=issue.read,
            criteria=criteria,
            watcher=watcher,
            dod_state=None
            if (state := None if state_of is None else state_of(ticket_id)) is None
            else count_answered(state, recorded),
            answered=answered,
        )

    def _set_done(
        self,
        ticket_id: str,
        ruling: ModelCloseoutRuling,
        judged: ModelExpectedTicket | None,
    ) -> tuple[str | None, str | None]:
        """Send Done for a ticket the decision node allowed: ``(state set, why it did not read back)``.

        The verdict is stored before the write, so no Done exists without it, and the earlier record is put back
        when the ticket does not read Done.
        """
        if self.closeout is None or not ruling.may_close:
            raise RuntimeError(f"{ticket_id}: no decision allows this Done")
        previous = self.closeout.record(ticket_id, ruling.verdict)
        try:
            self.linear.set_done(ticket_id, judged)
        except LiveWriteRefusedError:
            # Nothing was sent, so no Done rests on the new record.
            self.closeout.record(ticket_id, previous)
            raise
        except TicketDoneUnconfirmedError as exc:
            # The write node read the ticket back itself and says which restore happened.
            self.closeout.record(ticket_id, previous)
            return None, f"set Done did not read back as Done: {exc}"
        except Exception:
            # A refused or unanswered write: the new record stays only if the ticket may read Done.
            with contextlib.suppress(Exception):
                if self.linear.read_issue(ticket_id).state != "Done":
                    self.closeout.record(ticket_id, previous)
            raise
        read_back = self.linear.read_issue(ticket_id).state
        if read_back == "Done":
            return "Done", None
        self.closeout.record(ticket_id, previous)
        return (
            None,
            f"set Done did not read back as Done: the ticket reads {read_back or 'no state'}",
        )

    def _run_order(self, plan: ModelSprintCloserPlan) -> TicketReadOrder | None:
        """The order this run sorts by and marks. A dry run's is over its own two files, under the live one's lock, so
        previews move on through the list and a live run's order stays as it was."""
        return (
            replace(order, read_file=DRY_READ_ORDER_FILE, unread_file=DRY_UNREAD_FILE)
            if (order := self.read_order) and plan.dry_run
            else order
        )

    def _unread(
        self,
        plan: ModelSprintCloserPlan,
        ticket_id: str,
        reason: str,
        assignee: str | None = None,
    ) -> ModelTicketOutcome:
        """The ticket was not read: it is not judged, nothing is written, and the next run of the same kind takes it first."""
        logger.warning("%s: ticket not read: %s", ticket_id, reason)
        if order := self._run_order(plan):
            order.mark_unread(ticket_id)
        return ModelTicketOutcome(
            ticket_id=ticket_id,
            assignee=assignee,
            verdict=EnumCloserVerdict.LEAVE,
            action=EnumCloserAction.NO_CHANGE,
            dry_run=plan.dry_run,
            unread_reason=reason[:500],
        )

    def run_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome:
        mine = self._for_activity(plan.limits or self.limits_reader(False))
        return mine.judge_ticket(plan, ticket_id)

    def judge_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome:
        """Read, judge and write one ticket with these sources' own limits: ``run_ticket`` calls it on its copy."""
        claim = None if plan.dry_run else plan.claim
        started = time.monotonic()
        # Numbered before the read, so a ticket whose activity fails does not stay first.
        order = self._run_order(plan)
        if order:
            order.mark(ticket_id)
        try:
            issue = self.linear.read_issue(ticket_id)
        except RuntimeError as exc:
            return self._unread(plan, ticket_id, str(exc))
        if order:
            order.mark_read(ticket_id)
        reading: tuple[str | None, str | None, tuple[ModelCheckResult, ...]] | None = (
            None
        )
        if not issue.closed:
            reading, waited = self._read_checks(plan, ticket_id, started)
            # A wait makes the first read of the ticket old: read it again before any write.
            if waited:
                try:
                    issue = self.linear.read_issue(ticket_id)
                except RuntimeError as exc:
                    return self._unread(plan, ticket_id, str(exc), issue.assignee)
        name = issue.assignee
        _, ticked = parse_criteria(issue.description)
        criteria, requirement_holds = read_requirements(issue.description)
        bodies = list(issue.comment_bodies)  # newest first
        if issue.closed or reading is None:
            return ModelTicketOutcome(
                ticket_id=ticket_id,
                assignee=name,
                verdict="leave",
                action=EnumCloserAction.NO_CHANGE,
                missing=(f"already {issue.state}",),
                dry_run=plan.dry_run,
                close_report=None
                if claim is None
                else ModelCloseReport(observed_done=issue.state == "Done"),
            )
        unread_reason = _unread_reason(reading)
        if unread_reason:
            return self._unread(plan, ticket_id, unread_reason, name)
        contract_ref, contract_error, checks = reading
        if not checks and contract_error is None:
            contract_error = "dod_verify reported no checks"
        watcher = self.pr_state() if self.pr_state else None
        merged_prs, open_pr_ids = self._pr_facts(ticket_id, watcher)
        rows, rows_error = self._rows(ticket_id)
        falsifiers = parse_falsifiers(issue.description)
        readings: tuple[ModelCriterionReading, ...] | None = None
        readings_error: str | None = None
        changes: tuple[ModelMergedChange, ...] | None = None
        containments: tuple[ModelChangeContainment, ...] = ()
        if lab_reading_labels(falsifiers):
            readings, readings_error, changes, containments = self._lab_facts(
                ticket_id, merged_prs
            )
        recorded = self._recorded_facts(ticket_id, checks, merged_prs)
        evidence = ModelTicketEvidence(
            recorded_runs=recorded,
            ticket_id=ticket_id,
            title=issue.title,
            state=issue.state,
            assignee=name,
            is_collaborator=name is not None and name not in plan.owner_assignees,
            criteria=criteria,
            criteria_ticked=ticked,
            falsifiers=falsifiers,
            requirement_holds=requirement_holds,
            criterion_hashes=contract_pin_hashes(issue.description),
            criterion_texts=criteria_by_label(issue.description),
            readings=readings,
            readings_error=readings_error,
            merged_changes=changes,
            containments=containments,
            contract_ref=contract_ref,
            contract_error=contract_error,
            checks=checks,
            seen_running=read_seen_running(ticket_id, rows),
            seen_running_error=rows_error,
            merged_prs=merged_prs,
            open_prs=open_pr_ids,
            child_count=issue.child_count,
        )
        decide = SprintCloserDecision(plan.actor, last_fingerprint(bodies))
        decision = decide.handle(evidence)
        owed = readings_owed(evidence, decision.eligibility)
        ruling: ModelCloseoutRuling | None = None
        if decision.eligibility.verdict is EnumCloserVerdict.CLOSE:
            ruling = self._ask_closeout(
                issue,
                ticket_id,
                criteria,
                watcher,
                decision.eligibility.lab_answered,
                recorded,
            )
            if not ruling.may_close:
                decision = decide.handle(evidence, closeout_missing=ruling.missing)
        commented = False
        state_set: str | None = None
        unread_back: str | None = None
        refused: ModelLiveWriteDecision | None = None
        ready: ModelCloseReady | None = None
        report: ModelCloseReport | None = None
        if claim is not None and not plan.dry_run:
            # A claimed run writes nothing: it says whether the ticket may close, and the starter's dispatch sends.
            now_read = self.linear.read_issue(ticket_id)
            current = now_read.state
            held_back = _not_ready_reason(decision, ruling, ticket_id, issue, now_read)
            report = ModelCloseReport(
                observed_done=current == "Done", detail=held_back or ""
            )
            if held_back is None and ruling is not None:
                ready = ModelCloseReady(
                    ticket_id=ticket_id,
                    ticket_state=current,
                    expected=issue.read.judged if issue.read else None,
                    assignee=name or "",
                    evidence_head=contract_ref or "",
                    verdict=ruling.verdict,
                    verdict_home=verdict_home_id(self.linear.state_dir),
                )
        elif not plan.dry_run:
            comment = decision.comment
            try:
                if decision.action is EnumCloserAction.SET_DONE and ruling is not None:
                    # The state changes first. A refused change raises here; a change that does not read back as
                    # Done leaves no comment, so no comment ever says Done for a ticket that is not.
                    state_set, unread_back = self._set_done(
                        ticket_id, ruling, issue.read.judged if issue.read else None
                    )
                    if unread_back:
                        comment = None
                        logger.warning("%s: %s", ticket_id, unread_back)
                if comment:
                    self.linear.comment(ticket_id, comment)
                    commented = True
            except LiveWriteRefusedError as exc:
                # No approval for this write: no further write is tried for the ticket in this run.
                refused = exc.decision
                logger.warning("%s", refused.detail)
        return ModelTicketOutcome(
            close_ready=ready,
            close_report=report,
            ticket_id=ticket_id,
            assignee=name,
            verdict=decision.eligibility.verdict,
            action=decision.action,
            missing=decision.eligibility.missing,
            evidence=decision.eligibility.evidence,
            commented=commented,
            state_set=state_set,
            dry_run=plan.dry_run,
            error=unread_back,
            integration_rows_error=rows_error,
            readings_owed=owed,
            write_refusal=None if refused is None else refused.refusal,
            write_refusal_detail=None if refused is None else refused.detail,
        )


def _not_ready_reason(
    decision: ModelTicketDecision,
    ruling: ModelCloseoutRuling | None,
    ticket_id: str,
    judged: LinearIssue,
    now_read: LinearIssue,
) -> str | None:
    """What holds a claimed run back from "ready"; None when nothing does.

    The one condition of the ready answer and its report. It permits no write: the dispatch checks the claim.
    """
    judged_state, judged_assignee = judged.state, judged.assignee
    if now_read.state == "Done":
        return "not ready: the ticket reads Done already"
    if decision.action is EnumCloserAction.COMMENT_EVIDENCE:
        who = f"assigned to {judged_assignee}" if judged_assignee else "not assigned"
        return f"not ready: the ticket is {who}, so its state is not the closer's"
    if decision.action is not EnumCloserAction.SET_DONE or not (
        ruling is not None and ruling.may_close
    ):
        missing = "; ".join(decision.eligibility.missing)
        return f"not ready: the ticket is held: {missing}"[:300]
    if not now_read.state or now_read.state != judged_state:
        return (
            f"not ready: the ticket was judged in state {judged_state or 'unread'}"
            f" and now reads {now_read.state or 'unread'}"
        )
    if now_read.assignee != judged_assignee:
        return "not ready: the ticket was reassigned after it was judged"
    if judged.identifier != ticket_id or now_read.identifier != ticket_id:
        return "not ready: a read names a different ticket from the one being judged"
    if judged.read is None or judged.read.judged is None:
        return "not ready: the judged ticket evidence is missing"
    if now_read.read is None or now_read.read.judged != judged.read.judged:
        return "not ready: the judged ticket evidence changed or could not be read"
    return None


def readings_owed_held_reason(dry_run: bool) -> str | None:
    """Why a run with this plan sends no list of owed readings, or None when it sends one.

    The run by hand and the workflow both ask here. The reader of the topic loads work from the newest list, so a dry
    run puts none there.
    """
    return READINGS_OWED_HELD_BY_DRY_RUN if dry_run else None


def readings_owed_publication_error(
    sources: ProtocolSprintCloserSources, owed: ModelReadingsOwedList
) -> str | None:
    """Put the run's list on the bus once; why it could not be, or None. It never raises: the run ends normally."""
    try:
        sources.publish_readings_owed(owed)
    except Exception as exc:
        logger.warning("the list of owed readings was not published: %s", exc)
        return f"{type(exc).__name__}: {exc}"[:500]
    return None


def _own_contract() -> dict[str, Any]:
    """The node's own contract.yaml."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return cast("dict[str, Any]", yaml.safe_load(text))


def _declared_closer_setting(name: str) -> object:
    """One value of the node's own contract.yaml ``sprint_closer`` section."""
    return _own_contract()["sprint_closer"][name]


def readings_owed_publication() -> tuple[str, float]:
    """The topic of the owed readings list and the seconds one publication may take, as the contract declares them."""
    return str(_declared_closer_setting("readings_owed_topic")), float(
        str(_declared_closer_setting("readings_owed_publish_timeout_seconds"))
    )


def _contract_default(name: str) -> str:
    """The default the node's own contract.yaml declares for one of its env settings."""
    return str(_own_contract()["env_dependencies"][name]["default"])


def _declared_running_receipts() -> dict[str, dict[str, str]]:
    """The receipt source the node's contract declares for each repository."""
    return cast(
        "dict[str, dict[str, str]]", _declared_closer_setting("running_receipts")
    )


def _registry_address_name() -> str:
    """The settings-store name the lab rollout's contract declares for its registry address: one stored value."""
    text = (
        resources.files("omnimarket.nodes.node_lab_rollout_scheduled_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["settings_store"]["registry_url"])


def _running_image_declared() -> dict[str, Any]:
    """The read's time limit and the folder the rollout's setting is held in, as the node's contract declares them."""
    declared = _own_contract()["sprint_closer"]["running_image"]
    return {
        "timeout_seconds": int(declared["timeout_seconds"]),
        "registry_setting_folder": str(declared["registry_setting_folder"]),
    }


def read_every_record(
    open_bus: OpenBus, topics: Sequence[str], timeout_s: float
) -> tuple[Sequence[bytes], ...]:
    """Every record each topic keeps, one topic after the other in the order given.

    The snapshot reader keeps one record per key, and a lab work request is keyed by its host: through it all but the
    newest request of a host would be lost.
    """

    async def read() -> tuple[Sequence[bytes], ...]:
        async with open_bus() as bus:
            reader = cast(ProtocolTopicEndReader, bind_bus_record_reader(bus))
            kept: list[Sequence[bytes]] = []
            for topic in topics:
                records = await reader.read_to_end(topic)
                kept.append([r.value for r in records if r.value])
            return tuple(kept)

    return asyncio.run(asyncio.wait_for(read(), timeout_s))


def live_sources_from_env(
    home_root: Path,
    *,
    closeout_node: ProtocolCloseoutNode | None = None,
    verifier_receipt: VerifierReceipt | None = None,
    approval_read: Callable[[ModelStrictApprovalReadRequest], ModelLiveApprovalReading]
    | None = None,
    running: tuple[Any, ...] | None = None,
    ticket_list: ProtocolTicketListRead | None = None,
    ticket_choice: ProtocolTicketChoice | None = None,
) -> LiveSprintCloserSources:
    def setting(name: str) -> str:
        return os.environ.get(name, "").strip() or _contract_default(name)

    topic = setting("ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_TOPIC")
    bus_lane = setting("ONEX_SPRINT_CLOSER_BUS_LANE")
    bootstrap = os.environ.get("ONEX_SPRINT_CLOSER_KAFKA_BOOTSTRAP", "").strip() or None
    state_dir = Path(
        os.environ.get(
            "ONEX_SPRINT_CLOSER_STATE_DIR",
            str(home_root / ".onex_state" / "sprint-closer"),
        )
    )

    def read_rows(window_s: float) -> Sequence[bytes]:
        return read_integration_publications(
            topic=topic,
            bus_lane=bus_lane,
            kafka_bootstrap=bootstrap,
            root=workspace_root(os.environ),
            window_s=window_s,
        )

    def read_readings(window_s: float) -> Sequence[bytes]:
        (rows,) = read_every_record(
            lambda: open_lane_bus(
                bus="kafka",
                lane=None if bootstrap else bus_lane,
                kafka_bootstrap=bootstrap,
                root=workspace_root(process_environment()),
            ),
            (setting("ONEX_SPRINT_CLOSER_CRITERION_READINGS_TOPIC"),),
            window_s,
        )
        return rows

    overlay = load_scope_overlay()
    watcher_path = watcher_state_path(home_root)

    def read_pr_state() -> Mapping[str, object] | None:
        state, _why = read_watcher_state(watcher_path, datetime.now(UTC), overlay)
        return state

    closeout = None
    if closeout_node is not None and verifier_receipt is not None and running:
        compose, *handlers = running
        declared_overlay = with_declared_sources(overlay, _declared_running_receipts())
        closeout = CloseoutDecision(
            node=closeout_node,
            verifier_receipt=verifier_receipt,
            home_root=home_root,
            overlay=declared_overlay,
            verdicts=DoneVerdictStore(state_dir),
            receipts=build_runtime_receipts(process_environment()),
            **compose(
                *handlers,
                _running_image_declared(),
                _registry_address_name(),
                home_root,
                declared_overlay,
            ),
            plugin_record=Path(
                setting("ONEX_SPRINT_CLOSER_PLUGIN_RECORD")
            ).expanduser(),
        )

    def publish_owed(owed: ModelReadingsOwedList) -> None:
        topic, timeout_s = readings_owed_publication()

        async def publish() -> None:
            async with open_lane_bus(
                bus="kafka",
                lane=None if bootstrap else bus_lane,
                kafka_bootstrap=bootstrap,
                root=workspace_root(process_environment()),
            ) as bus:
                await bus.publish(
                    topic,
                    READINGS_OWED_KEY,
                    owed.model_dump_json().encode("utf-8"),
                )

        asyncio.run(asyncio.wait_for(publish(), timeout_s))

    def read_runs(window_s: float) -> tuple[Sequence[bytes], Sequence[bytes]]:
        receipts, requests = read_every_record(
            lambda: open_lane_bus(
                bus="kafka",
                lane=None if bootstrap else bus_lane,
                kafka_bootstrap=bootstrap,
                root=workspace_root(process_environment()),
            ),
            record_topics(),
            window_s,
        )
        return receipts, requests

    # The one lane of this command: the approval's read and the ticket call get this value (OMN-28562).
    approval = (
        None
        if approval_read is None
        else StrictApprovalReader(approval_read, bus_lane=bus_lane)
    )
    sources = LiveSprintCloserSources(
        recorded_runs=read_runs,
        readings_owed_publisher=publish_owed,
        linear=LinearTicketNode(closer_ticket_call(bus_lane, approval), state_dir),
        bus_lane=bus_lane,
        dod=DodVerifyCall(
            home_root=home_root,
            python=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHON", sys.executable),
            extra_pythonpath=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHONPATH"),
            lab_checks_by_record=True,
        ),
        integration_rows=read_rows,
        criterion_readings=read_readings,
        pr_state=read_pr_state,
        overlay=overlay,
        ticket_list_dir=str(
            home_root / str(_declared_closer_setting("ticket_list_dir"))
        ),
        ticket_list=ticket_list,
        ticket_choice=ticket_choice,
        read_order=TicketReadOrder(state_dir),
        closeout=closeout,
    )
    return sources
