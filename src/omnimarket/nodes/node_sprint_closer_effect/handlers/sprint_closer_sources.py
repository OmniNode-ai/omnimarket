# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Where the closer reads and writes: node_linear_ticket_write_effect (tickets, comments, state), dod_verify (checks), the floor_integration_rows projection (readings).

Each source is behind :class:`ProtocolSprintCloserSources` so the workflow test can run with a fake.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from importlib import resources
from pathlib import Path
from typing import Protocol, cast

import yaml
from pydantic import ValidationError

from omnimarket.enums.enum_dod_verify_unresolved_cause import (
    EnumDodVerifyUnresolvedCause,
)
from omnimarket.handlers.floor_projection.integration_rows import (
    newest_pass,
    read_integration_publications,
)
from omnimarket.handlers.linear_snapshot_file import SnapshotUnreadError
from omnimarket.handlers.overlay_store.bus_opener import workspace_root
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
from omnimarket.models.model_linear_snapshot import (
    ModelLinearSnapshot,
)
from omnimarket.models.model_ticket_io import ModelCreateTicketResult
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_by_pr_rules import (
    merged_from_watcher,
    open_prs,
)
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_pr_sources import (
    clone_path,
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
    write_state,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_criteria import (
    parse_criteria,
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
    read_containments,
    read_criterion_readings,
    readings_owed,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_recorded_run import (
    RowsReader,
    claim_rows_via_node,
    count_answered,
    read_recorded_run_settings,
    read_recorded_runs,
    read_writer_lanes,
    record_topic,
    recorded_run_answers,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_requirements import (
    read_requirements,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_running_build import (
    JoinedRuntimeReceipts,
    build_running_build_receipts,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_ticket_list import (
    choose_tickets,
    read_ticket_list,
)
from omnimarket.nodes.node_sprint_closer_effect.models.model_sprint_closer import (
    EnumCheckRetryCause,
    EnumCheckStatus,
    EnumCloserAction,
    EnumCloserVerdict,
    ModelChangeContainment,
    ModelCheckResult,
    ModelCloseoutRuling,
    ModelMergedChange,
    ModelSprintCloserPlan,
    ModelTicketEvidence,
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
from omnimarket.occ_contract_pin import contract_pin_hashes

logger = logging.getLogger(__name__)

_FP = re.compile(re.escape(FINGERPRINT_PREFIX) + r"([0-9a-f]{16})")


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


class ProtocolSprintCloserSources(Protocol):
    batch_width: int
    run_budget_seconds: int

    def list_tickets(self, plan: ModelSprintCloserPlan) -> ModelTicketSelection: ...

    def run_ticket(
        self, plan: ModelSprintCloserPlan, ticket_id: str
    ) -> ModelTicketOutcome: ...


NODE_ID = "node_linear_ticket_write_effect"
CLOSED_STATES = frozenset({"Done", "Canceled", "Cancelled", "Duplicate"})
STATE_FILE = "closer-comments.json"
READ_ORDER_FILE = "closer-read-order.json"
UNREAD_FILE = "closer-read-unread.json"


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

    def _numbers(self) -> dict[str, int]:
        path = self.state_dir / READ_ORDER_FILE
        if not path.is_file():
            return {}
        return cast(dict[str, int], json.loads(path.read_text(encoding="utf-8")))

    def numbers(self) -> dict[str, int]:
        """The number to sort each ticket by: an unread one below zero, so it precedes a ticket with no number (zero)."""
        numbers = self._numbers()
        unread = self._unread()
        above = max(numbers.values(), default=0) + 1
        return numbers | {i: numbers.get(i, 0) - above for i in unread}

    def _unread(self) -> dict[str, int]:
        """Each unread ticket and the number its refused read took."""
        path = self.state_dir / UNREAD_FILE
        if not path.is_file():
            return {}
        return cast(dict[str, int], json.loads(path.read_text(encoding="utf-8")))

    def mark_unread(self, ticket_id: str) -> None:
        with self._lock:
            unread = self._unread()
            unread[ticket_id] = self._numbers().get(ticket_id, 0)
            write_state(self.state_dir / UNREAD_FILE, unread)

    def mark_read(self, ticket_id: str) -> None:
        with self._lock:
            unread = self._unread()
            if unread.pop(ticket_id, None) is not None:
                write_state(self.state_dir / UNREAD_FILE, unread)

    def mark(self, ticket_id: str) -> None:
        with self._lock:
            numbers = self._numbers()
            numbers[ticket_id] = max(numbers.values(), default=0) + 1
            write_state(self.state_dir / READ_ORDER_FILE, numbers)


class ProtocolCriterionReadings(Protocol):
    """The publications of lab readings, as ``integration_rows`` hands over integration rows."""

    def __call__(self) -> Sequence[bytes]: ...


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
    """

    bus_lane: str = "dev"
    lane: str = "sprint-closer-workflow"
    timeout_seconds: float = 90.0
    call: ProtocolTicketWriteCall | None = None

    def _call(self) -> ProtocolTicketWriteCall:
        if self.call is not None:
            return self.call
        return bus_ticket_call(bus_lane=self.bus_lane, timeout_s=self.timeout_seconds)

    def __call__(self, payload: dict[str, object]) -> dict[str, object]:
        request = ModelTicketWriteRequest.model_validate(
            {
                **payload,
                "correlation_id": uuid.uuid4(),
                "requested_by_lane": self.lane,
            }
        )
        try:
            try:
                terminal = self._call()(request)
            except TicketBusCallError as exc:
                # The bus call chains a TimeoutError when the request went out and nothing answered.
                if request.operation.value != "transition" or not isinstance(
                    exc.__cause__, TimeoutError
                ):
                    raise
                logger.warning(
                    "%s transition: no_terminal, retrying once", request.ticket_id
                )
                terminal = self._call()(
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
        digest = hashlib.sha256(
            json.dumps(fields, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        return self.run(
            {
                "operation": operation,
                "ticket_id": ticket_id,
                "idempotency_key": f"{ticket_id}:{operation}:{digest}",
                **fields,
            }
        )

    def _comments(self) -> dict[str, str]:
        path = self.state_dir / STATE_FILE
        if not path.is_file():
            return {}
        return cast(dict[str, str], json.loads(path.read_text(encoding="utf-8")))

    def read_issue(self, ticket_id: str) -> LinearIssue:
        out = self._request("read", ticket_id)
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

    def set_done(self, ticket_id: str) -> None:
        self._request("transition", ticket_id, state="Done")


@dataclass
class DodVerifyCall:
    """Runs node_dod_verify as a process, first from the registry root, then from the contract's own clone."""

    home_root: Path
    python: str = sys.executable
    extra_pythonpath: str | None = None
    timeout_seconds: int = 900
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
    integration_rows: Callable[[], Sequence[bytes]] | None = None
    # Reads what the recorded-run event topic holds; None: no source of records is declared.
    recorded_runs: ProtocolCriterionReadings | None = None
    # The claim rows that name the writing lanes of a ticket.
    claim_rows: RowsReader | None = None
    # Reads the stored lab readings; None: no source of readings is declared.
    criterion_readings: ProtocolCriterionReadings | None = None
    # The current PR watcher state, None when it cannot be read as current; None reader: the PR facts stay unread.
    pr_state: Callable[[], Mapping[str, object] | None] | None = None
    overlay: ModelCloseoutScopeOverlay | None = None
    # The hourly ticket list and when it was written; None: no list is wired, so a run reads no ticket.
    read_list: Callable[[], tuple[ModelLinearSnapshot, datetime]] | None = None
    # None: tickets are read in the order of their ids.
    read_order: TicketReadOrder | None = None
    # Asked before any Done; None: nothing answers, so no ticket is set Done.
    closeout: ProtocolCloseoutDecision | None = None
    # Tickets read at once, and the seconds after which a run starts no new batch.
    batch_width: int = field(
        default_factory=lambda: int(_contract_default("ONEX_SPRINT_CLOSER_BATCH_WIDTH"))
    )
    run_budget_seconds: int = field(
        default_factory=lambda: int(
            _contract_default("ONEX_SPRINT_CLOSER_RUN_BUDGET_S")
        )
    )
    # A ticket left only by checks that can run later is read again: the wait before each new read, the reads in
    # all, and the seconds of the activity limit no read may use, kept for the ticket's writes.
    unrun_retry_wait_seconds: int = field(
        default_factory=lambda: int(
            _contract_default("ONEX_SPRINT_CLOSER_UNRUN_RETRY_WAIT_S")
        )
    )
    unrun_max_tries: int = field(
        default_factory=lambda: int(
            _contract_default("ONEX_SPRINT_CLOSER_UNRUN_MAX_TRIES")
        )
    )
    unrun_write_reserve_seconds: int = field(
        default_factory=lambda: int(
            _contract_default("ONEX_SPRINT_CLOSER_UNRUN_WRITE_RESERVE_S")
        )
    )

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
        try:
            return self.integration_rows(), None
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
            try:
                readings = read_criterion_readings(ticket_id, self.criterion_readings())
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
            try:
                runs = read_recorded_runs(ticket_id, self.recorded_runs())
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
        containments = containments_of(
            [(r.repository, r.revision) for r in runs], changes or (), home, self.overlay
        )
        settings, limit_error = read_recorded_run_settings()
        writers = (
            None
            if self.claim_rows is None
            else read_writer_lanes(
                ticket_id,
                changes,
                None if settings is None else settings.writer_lookback_s,
                self.claim_rows,
            )
        )
        return recorded_run_answers(
            ticket_id=ticket_id,
            checks=checks,
            runs=runs,
            records_error=error,
            changes=changes,
            containments=containments,
            settings=settings,
            limit_error=limit_error,
            writer_lanes=writers,
            now=datetime.now(UTC),
        )

    def list_tickets(self, plan: ModelSprintCloserPlan) -> ModelTicketSelection:
        if plan.ticket_ids:
            return ModelTicketSelection(ticket_ids=plan.ticket_ids)
        if self.read_list is None:
            return ModelTicketSelection(list_unread="no ticket list is wired")
        try:
            snapshot, written = self.read_list()
        except SnapshotUnreadError as exc:
            return ModelTicketSelection(list_unread=str(exc))
        numbers = self.read_order.numbers() if self.read_order else {}
        choice = choose_tickets(snapshot, numbers)
        return ModelTicketSelection(
            ticket_ids=choice.ticket_ids,
            listed=choice.listed,
            left_out=choice.left_out,
            list_read_at=written.strftime("%Y-%m-%dT%H:%M:%SZ"),
        )

    def _read_checks(
        self, plan: ModelSprintCloserPlan, ticket_id: str, started: float
    ) -> tuple[tuple[str | None, str | None, tuple[ModelCheckResult, ...]], bool]:
        """The ticket's dod_verify reading, and whether a wait passed; read again while only checks that can run later are unrun.

        A new read starts only when the wait and a read as long as the longest so far end inside the activity limit,
        and its processes are cut at that limit. A new read that returns no check keeps the earlier reading, so the
        ticket is left naming why its checks did not run.
        """
        deadline = (
            started + plan.activity_timeout_seconds - self.unrun_write_reserve_seconds
        )
        before = time.monotonic()
        reading = self.dod.run(ticket_id)
        longest = time.monotonic() - before
        waited = False
        for attempt in range(2, self.unrun_max_tries + 1):
            if not only_retryable_unrun(reading[2]):
                break
            if time.monotonic() + self.unrun_retry_wait_seconds + longest > deadline:
                break
            logger.info(
                "%s: checks unrun for a passing cause; read %d of %d after %ds",
                ticket_id,
                attempt,
                self.unrun_max_tries,
                self.unrun_retry_wait_seconds,
            )
            time.sleep(self.unrun_retry_wait_seconds)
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
        self, ticket_id: str, ruling: ModelCloseoutRuling
    ) -> tuple[str | None, str | None]:
        """Send Done for a ticket the decision node allowed: ``(state set, why it did not read back)``.

        The verdict is stored before the write, so no Done exists without it, and the earlier record is put back
        when the ticket does not read Done.
        """
        if self.closeout is None or not ruling.may_close:
            raise RuntimeError(f"{ticket_id}: no decision allows this Done")
        previous = self.closeout.record(ticket_id, ruling.verdict)
        try:
            self.linear.set_done(ticket_id)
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

    def _unread(
        self,
        plan: ModelSprintCloserPlan,
        ticket_id: str,
        reason: str,
        assignee: str | None = None,
    ) -> ModelTicketOutcome:
        """The ticket was not read: it is not judged, nothing is written, and the next run takes it first."""
        logger.warning("%s: ticket not read: %s", ticket_id, reason)
        if self.read_order:
            self.read_order.mark_unread(ticket_id)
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
        started = time.monotonic()
        # Numbered before the read, so a ticket whose activity fails does not stay first.
        if self.read_order:
            self.read_order.mark(ticket_id)
        try:
            issue = self.linear.read_issue(ticket_id)
        except RuntimeError as exc:
            return self._unread(plan, ticket_id, str(exc))
        if self.read_order:
            self.read_order.mark_read(ticket_id)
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
        if not plan.dry_run:
            comment = decision.comment
            if decision.action is EnumCloserAction.SET_DONE and ruling is not None:
                # The state changes first. A refused change raises here; a change that does not read back as Done
                # leaves no comment, so no comment ever says Done for a ticket that is not.
                state_set, unread_back = self._set_done(ticket_id, ruling)
                if unread_back:
                    comment = None
                    logger.warning("%s: %s", ticket_id, unread_back)
            if comment:
                self.linear.comment(ticket_id, comment)
                commented = True
        return ModelTicketOutcome(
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
        )


def _ticket_list_dir() -> str:
    """The folder of the hourly ticket list under the registry root, as this node's contract declares it."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return str(yaml.safe_load(text)["sprint_closer"]["ticket_list_dir"])


def _contract_default(name: str) -> str:
    """The default the node's own contract.yaml declares for one of its env settings."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    entry = yaml.safe_load(text)["env_dependencies"][name]
    return str(entry["default"])


def _runtime_receipts(
    home_root: Path, overlay: ModelCloseoutScopeOverlay
) -> JoinedRuntimeReceipts:
    """The lab-pass receipts and the running dev build's own, asked together (OMN-28273)."""
    text = (
        resources.files("omnimarket.nodes.node_sprint_closer_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    declared = yaml.safe_load(text)["sprint_closer"]
    running = declared["running_build"]
    # The clone the merges are read from; a repository the scope does not list is looked for under the root.
    clone = next(
        (
            clone_path(home_root, r)
            for r in overlay.pr_repositories
            if r.name == running["repository"]
        ),
        home_root / running["repository"],
    )
    environ = process_environment()
    return JoinedRuntimeReceipts(
        build_runtime_receipts(environ),
        build_running_build_receipts(
            running,
            clone=clone,
            environ=environ,
            snapshot_root=str(declared["store_snapshot_root"]),
        ),
    )


def live_sources_from_env(
    home_root: Path,
    *,
    closeout_node: ProtocolCloseoutNode | None = None,
    verifier_receipt: VerifierReceipt | None = None,
) -> LiveSprintCloserSources:
    def setting(name: str) -> str:
        return os.environ.get(name, "").strip() or _contract_default(name)

    topic = setting("ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_TOPIC")
    bus_lane = setting("ONEX_SPRINT_CLOSER_BUS_LANE")
    bootstrap = os.environ.get("ONEX_SPRINT_CLOSER_KAFKA_BOOTSTRAP", "").strip() or None
    window_s = float(setting("ONEX_SPRINT_CLOSER_INTEGRATION_ROWS_WINDOW_S"))
    state_dir = Path(
        os.environ.get(
            "ONEX_SPRINT_CLOSER_STATE_DIR",
            str(home_root / ".onex_state" / "sprint-closer"),
        )
    )

    def read_rows() -> Sequence[bytes]:
        return read_integration_publications(
            topic=topic,
            bus_lane=bus_lane,
            kafka_bootstrap=bootstrap,
            root=workspace_root(os.environ),
            window_s=window_s,
        )

    overlay = load_scope_overlay()
    watcher_path = watcher_state_path(home_root)

    def read_pr_state() -> Mapping[str, object] | None:
        state, _why = read_watcher_state(watcher_path, datetime.now(UTC), overlay)
        return state

    closeout = None
    if closeout_node is not None and verifier_receipt is not None:
        closeout = CloseoutDecision(
            node=closeout_node,
            verifier_receipt=verifier_receipt,
            home_root=home_root,
            overlay=overlay,
            verdicts=DoneVerdictStore(state_dir),
            receipts=_runtime_receipts(home_root, overlay),
        )

    def read_runs() -> Sequence[bytes]:
        return read_integration_publications(
            topic=record_topic(),
            bus_lane=bus_lane,
            kafka_bootstrap=bootstrap,
            root=workspace_root(process_environment()),
            window_s=window_s,
        )

    return LiveSprintCloserSources(
        recorded_runs=read_runs,
        claim_rows=claim_rows_via_node(
            yaml.safe_load(
                resources.files("omnimarket.nodes.node_sprint_closer_effect")
                .joinpath("contract.yaml")
                .read_text(encoding="utf-8")
            )["sprint_closer"]["claim_rows_reader"]
        ),
        linear=LinearTicketNode(BusTicketCall(), state_dir),
        dod=DodVerifyCall(
            home_root=home_root,
            python=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHON", sys.executable),
            extra_pythonpath=os.environ.get("ONEX_SPRINT_CLOSER_DOD_PYTHONPATH"),
            child_env={name: setting(name) for name in ("DOD_VERIFY_CHECK_TIMEOUT_S",)},
            lab_checks_by_record=True,
        ),
        integration_rows=read_rows,
        pr_state=read_pr_state,
        overlay=overlay,
        read_list=partial(read_ticket_list, home_root / _ticket_list_dir()),
        read_order=TicketReadOrder(state_dir),
        closeout=closeout,
        batch_width=int(setting("ONEX_SPRINT_CLOSER_BATCH_WIDTH")),
        run_budget_seconds=int(setting("ONEX_SPRINT_CLOSER_RUN_BUDGET_S")),
        unrun_retry_wait_seconds=int(setting("ONEX_SPRINT_CLOSER_UNRUN_RETRY_WAIT_S")),
        unrun_max_tries=int(setting("ONEX_SPRINT_CLOSER_UNRUN_MAX_TRIES")),
        unrun_write_reserve_seconds=int(
            setting("ONEX_SPRINT_CLOSER_UNRUN_WRITE_RESERVE_S")
        ),
    )
