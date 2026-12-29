# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab Claude ``run`` path of the remote-lane runner, as a sequence of nodes (OMN-22848, plan T15).

(1) Refuse early: a shape other than the overlay's engines and placements, or a repository named
    without its sha, is ``unsupported-shape`` before any read; the ledger path is a required request field.
(2) Place: ``node_remote_lane_compute`` decides from the readings ``ProtocolLaneHostPool`` gives;
    no host is ``no-host`` (exit 75) and nothing is written.
(3) Claim: the CLAIM row (``host=``, ``key=``, ``ticket=``, ``run=``, the lane) goes through
    ``node_work_ledger_append_effect`` with the request id derived from ``lane-claim:<lane>:<attempt>``,
    which that effect deduplicates by its ``req=`` cell on the ledger itself, so a replay after a
    restart is seen too. Refused is ``claim-refused``, seen is ``already-claimed``, both exit 70
    and neither has made a host call.
(4) Start: ``node_remote_lane_start_effect`` prepares the worktree at the request's sha (when the
    lane names a repository) and starts the engine detached; an unsettled start is
    ``start-unresolved``: no TERMINAL, the CLAIM stays open, exit 1.
(5) Supervise: log lines go to the receipt; ``read_engine_exit`` is polled until the engine ends, or
    until the request's ``timeout_min`` runs out, which stops the engine as a stop request does.
(6) Close: ``node_remote_lane_close_compute`` decides the outcome from the exit code and the final
    message; one TERMINAL is appended, or a STATUS when the lane wrote its own closing row.

A stop request (the entry's SIGTERM) calls ``stop_engine``; only a confirmed exit runs step 6 with
the stopped outcome (exit 143). An engine that survives leaves the CLAIM open, the receipt
``stop-refused`` and no TERMINAL.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from omnibase_spi.contracts.services import (
    ModelLaneHostPoolRequest,
    ModelLaneHostRef,
    ModelLanePrepareWorktreeRequest,
    ModelLaneReadEngineExitRequest,
    ModelLaneReadLogTailRequest,
    ModelLaneStartEngineRequest,
    ModelLaneStopEngineRequest,
)
from omnibase_spi.protocols.lane import ProtocolLaneHostPool
from pydantic import ValidationError

from omnimarket.handlers.ledger_row_grammar import (
    DELEGATED_ZERO_REASON_RE,
)
from omnimarket.models.remote_lane_close.model_remote_lane_result import (
    ModelRemoteLaneResultRequest,
)
from omnimarket.models.remote_lane_host_call.model_remote_lane_host_call import (
    EnumLaneHostOperation,
    ModelRemoteLaneHostCall,
    ModelRemoteLaneHostCallResult,
)
from omnimarket.models.work_ledger_append.model_work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.handlers.handler_remote_lane_result import (
    HandlerRemoteLaneResult,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)
from omnimarket.nodes.node_remote_lane_start_effect.handlers.handler_remote_lane_start_effect import (
    HandlerRemoteLaneStartEffect,
)
from omnimarket.nodes.node_remote_lane_start_effect.protocols.protocol_engine_login_draw import (
    ProtocolEngineLoginDraw,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers import (
    handler_remote_lane_assignment as assignment_rules,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.adapter_host_availability import (
    HostAvailability,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_assignment import (
    HandlerRemoteLaneAssignment,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_assignment import (
    CLAIM_CONFLICT_PHRASE,
    OBSERVE_LEDGER_UNREAD_PHRASE,
    EnumClaimReading,
    EnumStartRefusalField,
    ModelStartJudgement,
    ModelStartVerdict,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_provisioning import (
    EnumLaneProvisioningPhase,
    ModelLaneProvisioningRecord,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start import (
    EXIT_CODES,
    EnumRemoteLaneStartOutcome,
    LaneHostPoolUnreadableError,
    ModelRemoteLaneStartObserved,
    ModelRemoteLaneStartReceipt,
    ModelRemoteLaneStartRequest,
    ModelRemoteLaneStartResult,
    ModelRemoteLaneStartSettings,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.provisioning import (
    LaneProvisioner,
    ProvisioningState,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.protocols.protocol_remote_lane_assignment import (
    ProtocolRemoteLaneAssignment,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    ProtocolLedgerReader,
)

#: The zero reasons a TERMINAL's delegation cell may carry: the closed list the ledger grammar enforces (OMN-27494).
DELEGATION_REASON_RE = DELEGATED_ZERO_REASON_RE

#: Namespace of the CLAIM request id: uuid5 of ``lane-claim:<lane>:<attempt>`` is the same id on
#: every replay, which the ledger append effect deduplicates by its ``req=`` cell.
CLAIM_NAMESPACE = uuid.UUID("5b0f6c1e-2848-4d15-9a6e-6c616e652d73")

DEFAULT_ASSIGNMENT_RULES: ProtocolRemoteLaneAssignment = assignment_rules


def claim_request_id(lane: str, attempt: int) -> uuid.UUID:
    return uuid.uuid5(CLAIM_NAMESPACE, f"lane-claim:{lane}:{attempt}")


def script_status(outcome: EnumRemoteLaneStartOutcome, exit_code: int) -> str:
    """The receipt ``status`` the runner script writes for this ending.

    The script's statuses for the four endings it shares with the node: ``done`` and ``lane-error``
    (engine ended, by exit code), ``no-host`` and ``ledger-refused`` (a refused CLAIM). An ending the
    script words differently or not at all keeps the node's own outcome value.
    """
    if outcome is EnumRemoteLaneStartOutcome.ENDED:
        return "done" if exit_code == 0 else "lane-error"
    if outcome is EnumRemoteLaneStartOutcome.CLAIM_REFUSED:
        return "ledger-refused"
    return outcome.value


class ProtocolReceiptSink(Protocol):
    def write(self, receipt: ModelRemoteLaneStartReceipt) -> None: ...


class InMemoryReceiptSink:
    """Keep every written receipt; the default sink."""

    def __init__(self) -> None:
        self.written: list[ModelRemoteLaneStartReceipt] = []

    def write(self, receipt: ModelRemoteLaneStartReceipt) -> None:
        self.written.append(receipt.model_copy(deep=True))


class DiscardReceiptSink:
    """Write nothing: the sink of an ``observe``-mode start, which leaves no receipt whatever way it ends."""

    def write(self, receipt: ModelRemoteLaneStartReceipt) -> None:
        return None


class FileReceiptSink:
    """Write ``<receipt_dir>/<lane>/<run_id>.json`` atomically."""

    def __init__(self, receipt_dir: str) -> None:
        self._dir = Path(receipt_dir)

    def path(self, receipt: ModelRemoteLaneStartReceipt) -> Path:
        return self._dir / receipt.lane / f"{receipt.run_id}.json"

    def _destination(self, receipt: ModelRemoteLaneStartReceipt) -> Path:
        path = self.path(receipt)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def create(self, receipt: ModelRemoteLaneStartReceipt) -> None:
        """Reserve the assigned run's receipt exclusively after its CLAIM."""
        path = self._destination(receipt)
        with path.open("x", encoding="utf-8") as file:
            file.write(json.dumps(receipt.model_dump(mode="json"), indent=2) + "\n")

    def write(self, receipt: ModelRemoteLaneStartReceipt) -> None:
        path = self._destination(receipt)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(receipt.model_dump(mode="json"), indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(path)


def final_message(lines: list[str]) -> str | None:
    """The engine's final message: the ``result`` of its last stream-json result event."""
    for line in reversed(lines):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            result = event.get("result")
            return result if isinstance(result, str) else None
    return None


def engine_events(lines: list[str]) -> tuple[dict[str, Any], ...] | None:
    """The engine's JSON events in log order (OMN-27914); None when the log holds none, so no call count is read from it."""
    events: list[dict[str, Any]] = []
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return tuple(events) or None


class RemoteLaneStartOrchestrator:
    """Run one lab lane from placement to close through injected nodes."""

    def __init__(
        self,
        *,
        settings: ModelRemoteLaneStartSettings,
        host_pool: ProtocolLaneHostPool,
        ledger: HandlerWorkLedgerAppendEffect,
        ledger_reader: ProtocolLedgerReader,
        host: HandlerRemoteLaneStartEffect,
        login: ProtocolEngineLoginDraw | None = None,
        placement: HandlerRemoteLanePlacement | None = None,
        close: HandlerRemoteLaneResult | None = None,
        receipts: ProtocolReceiptSink | None = None,
        echo: Callable[[str], None] = print,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] | None = None,
        stop_requested: Callable[[], bool] = lambda: False,
        requesting_host: str = "leader",
        host_availability: HostAvailability | None = None,
        draining_hosts: Callable[[], tuple[str, ...]] | None = None,
        snapshot_rows_reader: Callable[..., tuple[str, ...]] | None = None,
        rules: ProtocolRemoteLaneAssignment = DEFAULT_ASSIGNMENT_RULES,
        judge: Callable[
            [ModelStartJudgement], ModelStartVerdict
        ] = HandlerRemoteLaneAssignment.handle,
    ) -> None:
        self.settings = settings
        self.rules = rules
        self.judge = judge
        self.identity: str | None = None
        self._owns_receipt = False
        self.receipt_write_failed = False
        self.availability = host_availability
        self._draining_hosts = draining_hosts
        self.drain_read_error = ""
        self.host_pool = host_pool
        self._ledger = ledger
        self._reader = ledger_reader
        self._host = host
        self._login = login
        self.login_refusal = ""
        self.placement = placement or HandlerRemoteLanePlacement()
        self._close = close or HandlerRemoteLaneResult()
        # An observe-mode start writes no receipt on any ending (no host, unsupported shape, observed): the sink it is
        # given is replaced, so a file sink wired by the caller is never reached.
        self._receipts: ProtocolReceiptSink = (
            DiscardReceiptSink()
            if settings.start_mode == "observe"
            else (receipts or InMemoryReceiptSink())
        )
        self._echo = echo
        self._clock = clock
        self._sleep = sleep or (lambda _s: None)
        self._stop_requested = stop_requested
        self._requesting_host = requesting_host
        self._lines: list[str] = []
        self.started_at = self._clock()
        self._provisioner = LaneProvisioner(
            plan=settings.provisioning,
            host=host,
            echo=self.say,
            rows_reader=snapshot_rows_reader,
        )
        self._prov = ProvisioningState()
        self._engine_started = False

    # -------------------------------------------------------------- helpers

    def _provision(
        self,
        phase: EnumLaneProvisioningPhase,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        host_ref: ModelLaneHostRef,
        claim_row: str,
    ) -> ModelLaneProvisioningRecord | None:
        """Run the plan's steps of one phase; the receipt keeps every step's record, and a fatal failure comes back."""
        failed = self._provisioner.run_phase(
            phase,
            self._prov,
            request=request,
            host_ref=host_ref,
            claim_row=claim_row,
            engine_started=self._engine_started,
        )
        receipt.provisioning = list(self._prov.records)
        self._save(receipt)
        return failed

    def say(self, line: str) -> None:
        self._lines.append(line)
        self._echo(line)

    def read_draining(self) -> tuple[str, ...] | None:
        """The drain state at read time: the draining hosts, or ``None`` when the reader raises.

        A drain state that cannot be read is not an empty one: the start must not be placed or
        started as if no host were draining (OMN-24489); ``()`` when no reader is wired. The
        reader's error stands in ``_drain_read_error`` for the line that refuses the start.
        """
        if self._draining_hosts is None:
            return ()
        try:
            return tuple(self._draining_hosts())
        except (OSError, ValueError) as exc:
            self.drain_read_error = str(exc)
            return None

    def _recheck_draining(
        self, request: ModelRemoteLaneStartRequest
    ) -> tuple[str, ...] | None:
        """The drain state just before the engine starts: the caller's reader, else a fresh pool read.

        The pool snapshot is built from the hosts' capacity advertisements, which carry each host's drain mark, so a fresh
        read shows a host that started draining after the placement. ``None`` when the pool cannot be read.
        """
        if self._draining_hosts is not None:
            return self.read_draining()
        try:
            snapshot = self.host_pool.read_pool(
                ModelLaneHostPoolRequest(
                    engine=f"{request.engine}_{request.model}",
                    pinned_host=request.pinned_host,
                    lane=request.lane,
                )
            )
        except (LaneHostPoolUnreadableError, OSError, ValueError) as exc:
            self.drain_read_error = str(exc)
            return None
        return tuple(
            r.name
            for r in snapshot.readings
            if (r.lane_admission_refusal or "").startswith("draining")
        )

    def _stamp(self) -> str:
        return self._clock().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _save(self, receipt: ModelRemoteLaneStartReceipt) -> None:
        """Only the winner updates the file. A failed update cannot end supervision."""
        if not self._owns_receipt:
            return
        try:
            self._receipts.write(receipt)
        except OSError as exc:
            if self.identity is None:
                raise
            self._owns_receipt = False
            self.receipt_write_failed = True
            receipt.final = False
            self.say(
                f"REMOTE-LANE-RECEIPT-FAILED lane={receipt.lane} errno={exc.errno}"
            )

    def record_state(
        self, receipt: ModelRemoteLaneStartReceipt, state: str, **fields: object
    ) -> None:
        for name, value in fields.items():
            setattr(receipt, name, value)
        receipt.state = state
        receipt.states.append(state)
        # Do not publish an intermediate final receipt before the last write.
        if self.identity is None or not receipt.final:
            self._save(receipt)

    def result(
        self,
        outcome: EnumRemoteLaneStartOutcome,
        receipt: ModelRemoteLaneStartReceipt,
        exit_code: int | None = None,
        durable: bool = True,
    ) -> ModelRemoteLaneStartResult:
        code = EXIT_CODES[outcome] if exit_code is None else exit_code
        if outcome not in (
            EnumRemoteLaneStartOutcome.START_UNRESOLVED,
            EnumRemoteLaneStartOutcome.STOP_REFUSED,
        ):
            # Every ending that writes no TERMINAL-less open CLAIM is final, as the script's one exit is;
            # a close that did not land leaves the CLAIM open, so it is not final.
            receipt.final = durable
        if durable:
            receipt.status = script_status(outcome, code)
        else:
            # The script's word for a refused ledger write; the exit is never 0 for a close that did not land.
            receipt.status = "ledger-refused"
            code = code or 1
        if self.identity is not None:
            if self.receipt_write_failed:
                receipt.final = False
            self._save(receipt)
        self._finish_line(receipt, code)
        if self.identity is None:
            self._save(receipt)
        return ModelRemoteLaneStartResult(
            outcome=outcome,
            exit_code=code,
            host=receipt.host,
            lines=tuple(self._lines),
            receipt=receipt.model_copy(deep=True),
        )

    def _finish_line(self, receipt: ModelRemoteLaneStartReceipt, code: int) -> None:
        """The script's two closing lines: where the receipt is, then OK or FAILED with the status."""
        located = getattr(self._receipts, "path", None)
        if self._owns_receipt and callable(located):
            self.say(f"RECEIPT {located(receipt)}")
        elapsed = (self._clock() - self.started_at).total_seconds()
        self.say(
            f"{'OK' if code == 0 else 'FAILED'} remote-lane lane={receipt.lane} host={receipt.host or 'none'} "
            f"status={receipt.status} exit={code} duration_s={elapsed:.1f}"
        )

    @property
    def lines(self) -> tuple[str, ...]:
        return tuple(self._lines)

    def _cells(self, request: ModelRemoteLaneStartRequest, host: str) -> list[str]:
        cells = [
            f"lane={request.lane}",
            f"ticket={request.ticket}",
            f"host={host}",
            f"run={request.run_id}",
        ]
        if request.key:  # the fill's cell; a lane started by hand has no key
            cells.insert(3, f"key={request.key}")
        if request.parent:
            cells.append(f"parent={request.parent}")
        if request.escalation_reason:
            cells.append(f"escalation_reason={request.escalation_reason}")
        return cells

    def claim_cells(self, request: ModelRemoteLaneStartRequest, host: str) -> list[str]:
        head = self._cells(request, host)
        cells = [
            *head[:2],
            f"actor={self.settings.actor}",
            f"model={request.engine}-{request.model}",
            f"est ~{self._est_hours(request)} lane-hours; displaces {self.settings.displaces}; ({request.ticket})",
            *head[2:],
            f"priority={self.settings.priority}",
            self._worktree_cell(request),
        ]
        if self.identity is not None:
            cells.append(f"assignment={self.identity}")
        return cells

    def login_cells(
        self, host: ModelLaneHostRef, receipt: ModelRemoteLaneStartReceipt
    ) -> list[str]:
        """The CLAIM's ``login=`` and ``pool_label=`` cells: the label the host's token pool node draws, or ``none``.

        The draw is the pool node's own ``resolve`` (first unlimited label in draw order, limited and revoked
        labels skipped); each cell carries the label only, never a token value. A start with no draw wired
        (the in-memory default) writes no cell. The receipt names the drawn label (OMN-23550).
        The CLAIM carries the label twice: ``login=`` (read by the pool node's steering handler) and ``pool_label=``.
        """
        self.login_refusal = ""
        if self._login is None:
            return []
        drawn = self._login.draw_login(host)
        if drawn.state == "refused":
            # The pool holds a usable token and refused this start (the lanes-per-label cap, OMN-23636).
            self.login_refusal = drawn.refusal or "refused"
        receipt.login = drawn.label
        self.say(
            f"login host={host.name} label={drawn.label or 'none'}"
            + (f" ({drawn.detail})" if drawn.detail else "")
        )
        label = drawn.label or "none"
        return [f"login={label}", f"pool_label={label}"]

    def _worktree_path(self, request: ModelRemoteLaneStartRequest) -> str:
        return (
            f"{self.settings.host_run_root.rstrip('/')}/{request.run_id}/{request.repo}"
        )

    def _worktree_cell(self, request: ModelRemoteLaneStartRequest) -> str:
        """The CLAIM's worktree cell the ledger grammar requires (OMN-20148): the run's checkout, or none."""
        if request.repo:
            return f"worktree={self._worktree_path(request)}"
        return "worktree=none"

    def _est_hours(self, request: ModelRemoteLaneStartRequest) -> int:
        if request.timeout_min is None:
            return self.settings.est_hours
        return max(1, round(request.timeout_min / 60))

    def ledger_row(
        self,
        request: ModelRemoteLaneStartRequest,
        req_id: uuid.UUID,
        kind: str,
        cells: list[str],
        text: str,
        stamp: str,
    ) -> str | None:
        if self.identity is not None and not self.rules.cell_values_are_safe(
            (*cells, text)
        ):
            return None
        row = " | ".join(
            [
                stamp,
                kind,
                *cells,
                f"req={req_id}",
                text.replace("|", "/").replace("\n", " ")[:400],
            ]
        )
        if self.identity is not None and not self.rules.identity_cells_are_whole(
            row,
            request.lane,
            request.ticket,
            request.run_id,
            self.identity if kind == "CLAIM" else None,
            str(req_id),
        ):
            return None
        return row

    def _append(
        self,
        request: ModelRemoteLaneStartRequest,
        req_id: uuid.UUID,
        kind: str,
        cells: list[str],
        text: str,
    ) -> tuple[str, ModelWorkLedgerAppendReceipt] | EnumStartRefusalField:
        row = self.ledger_row(request, req_id, kind, cells, text, self._stamp())
        if row is None:
            return EnumStartRefusalField.ASSIGNMENT
        requested_at = self._clock()
        if kind == "CLAIM" and request.assignment is not None:
            end = request.assignment.lease_ends_at
            if end is None or self.rules.lease_is_over(requested_at, end):
                return EnumStartRefusalField.LEASE_ENDS_AT
        return row, self._ledger.handle(
            ModelWorkLedgerAppendRequest(
                request_id=req_id,
                rows=row,
                requested_by_lane=request.lane,
                requesting_host=self._requesting_host,
                requested_at=requested_at.astimezone(UTC),
            ),
            writer_principal=self.settings.ledger_writer_principal,
        )

    def _call(
        self, operation: EnumLaneHostOperation, **request: Any
    ) -> ModelRemoteLaneHostCallResult:
        return self._host.handle(
            ModelRemoteLaneHostCall(operation=operation, **request)
        )

    def read_claim(
        self, request: ModelRemoteLaneStartRequest, req_id: uuid.UUID
    ) -> EnumClaimReading:
        """Read once so both checks refer to the same row, including its ticket and run."""
        try:
            ledger = self._reader.read_text()
        except (OSError, ValueError):
            if self.identity is None:
                raise
            return EnumClaimReading.CONFLICT
        if self.identity is None:
            for line in ledger.splitlines():
                if f"req={req_id}" in (cell.strip() for cell in line.split("|")):
                    return EnumClaimReading.ALREADY
            return EnumClaimReading.ABSENT
        return assignment_rules.checked_claim(
            ledger, request, str(req_id), self.identity, self.rules
        )

    def claim_answer(
        self,
        receipt: ModelRemoteLaneStartReceipt,
        req_id: uuid.UUID,
        reading: EnumClaimReading,
        refused: str | None = None,
    ) -> ModelRemoteLaneStartResult:
        receipt.claim_request_id = str(req_id)
        if reading is EnumClaimReading.ALREADY:
            outcome = EnumRemoteLaneStartOutcome.ALREADY_CLAIMED
            self.say(
                f"REMOTE-LANE-ALREADY-CLAIMED lane={receipt.lane} req={req_id}: the ledger holds this attempt's CLAIM"
            )
        else:
            outcome = EnumRemoteLaneStartOutcome.CLAIM_REFUSED
            receipt.error = (
                refused
                if refused and reading is EnumClaimReading.ABSENT
                else CLAIM_CONFLICT_PHRASE
            )
            self.say(
                f"REMOTE-LANE-LEDGER-REFUSED lane={receipt.lane} kind=CLAIM: {receipt.error}"
            )
        self.record_state(receipt, outcome.value)
        return self.result(outcome, receipt)

    def _lane_closed_itself(self, receipt: ModelRemoteLaneStartReceipt) -> bool:
        """Read in ledger order, even for claims made in the same second."""
        try:
            text = self._reader.read_text()
        except (OSError, ValueError):
            if self.identity is None:
                raise
            return False
        return self.rules.lane_closed_by_row(
            text,
            receipt.lane,
            receipt.run_id,
            receipt.claim_request_id or "",
            self.identity is not None,
        )

    def engine_argv(
        self, request: ModelRemoteLaneStartRequest, brief: str
    ) -> tuple[str, ...]:
        return tuple(
            a.format(model=request.model, brief=brief, lane=request.lane)
            for a in self.settings.engine_argv
        )

    def observe(
        self,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        host_ref: ModelLaneHostRef,
        verdicts: Any,
        claim_cells: list[str],
    ) -> ModelRemoteLaneStartResult:
        """``start_mode: observe``: the start the node would make, as an event; nothing is written or called (OMN-22847).

        No CLAIM (the ledger is neither read nor written), no receipt file, no host call (so no ssh, no login draw and no
        process). The brief goes into the event as a reference (its sha-256 and size), and the engine command carries
        that reference where the real start carries the brief text.
        """
        brief_sha = hashlib.sha256(request.brief.encode("utf-8")).hexdigest()
        argv = self.engine_argv(request, f"<brief sha256:{brief_sha}>")
        observed = ModelRemoteLaneStartObserved(
            lane=request.lane,
            key=request.key,
            ticket=request.ticket,
            attempt=request.attempt,
            run_id=request.run_id,
            engine=request.engine,
            model=request.model,
            host=host_ref.name,
            host_target=host_ref.target,
            host_local=host_ref.local,
            account_label=None,
            account_label_source=(
                "drawn on the placed host over ssh when the start acts; "
                "observe mode makes no host call"
            ),
            claim_cells=tuple(claim_cells),
            engine_argv=argv,
            engine_environment_names=tuple(sorted(self.settings.engine_environment)),
            workdir=(
                self._worktree_path(request)
                if request.repo
                else f"{self.settings.host_run_root.rstrip('/')}/{request.run_id}"
            ),
            brief_sha256=brief_sha,
            brief_bytes=len(request.brief.encode("utf-8")),
            refused_hosts=tuple(
                f"{v.host}: {v.reason}" for v in verdicts if v.host != host_ref.name
            ),
            observed_at=(
                self.started_at if self.identity is not None else self._clock()
            ).astimezone(UTC),
        )
        self.say(
            "REMOTE-LANE-OBSERVED "
            + json.dumps(observed.model_dump(mode="json"), sort_keys=True)
        )
        receipt.state = EnumRemoteLaneStartOutcome.OBSERVED.value
        receipt.status = EnumRemoteLaneStartOutcome.OBSERVED.value
        receipt.final = True
        self.say(
            f"OK remote-lane-observe lane={request.lane} host={host_ref.name} status=observed exit=0 "
            "nothing written, nothing started"
            + (f", {OBSERVE_LEDGER_UNREAD_PHRASE}" if self.identity is not None else "")
        )
        return ModelRemoteLaneStartResult(
            outcome=EnumRemoteLaneStartOutcome.OBSERVED,
            exit_code=EXIT_CODES[EnumRemoteLaneStartOutcome.OBSERVED],
            host=host_ref.name,
            lines=tuple(self._lines),
            receipt=receipt.model_copy(deep=True),
            observed=observed,
        )

    # -------------------------------------------------------------- the sequence

    def run(self, request: ModelRemoteLaneStartRequest) -> ModelRemoteLaneStartResult:
        """Keep direct callers on the same workflow as the leader's handler."""
        from omnimarket.nodes.node_remote_lane_start_orchestrator.handlers.handler_remote_lane_start import (
            HandlerRemoteLaneStart,
        )

        return HandlerRemoteLaneStart.start(lambda _: self, request, self.rules)

    def begin(self, request: ModelRemoteLaneStartRequest) -> None:
        """Reset the per-request data before any placement, claim or receipt write."""
        self._lines = []
        self.started_at = self._clock()
        self._prov = ProvisioningState()
        self._engine_started = False
        assignment = request.assignment
        self.identity = (
            self.rules.assignment_identity_digest(assignment.run)
            if assignment is not None
            else None
        )
        self._owns_receipt = assignment is None
        self.receipt_write_failed = False

    def now(self) -> datetime:
        return self._clock()

    def reserve_receipt(self, receipt: ModelRemoteLaneStartReceipt) -> bool:
        """Only the successful creator may update an assigned receipt."""
        try:
            if isinstance(self._receipts, FileReceiptSink):
                self._receipts.create(receipt)
        except OSError:
            self.receipt_write_failed = True
            return False
        self._owns_receipt = True
        return True

    def append_claim(
        self,
        request: ModelRemoteLaneStartRequest,
        req_id: uuid.UUID,
        cells: list[str],
        text: str,
    ) -> tuple[str, ModelWorkLedgerAppendReceipt] | EnumStartRefusalField:
        return self._append(request, req_id, "CLAIM", cells, text)

    def launch(
        self,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        host_ref: ModelLaneHostRef,
        claim_row: str,
        assigned_argv: tuple[str, ...] | None,
    ) -> ModelRemoteLaneStartResult:
        assignment = request.assignment
        # (3b) Provision the host around the engine, in the overlay's order; a failed fatal step ends the start
        # with a closing row and no engine (the runner's own refusals), a failed other step is only recorded.
        fatal = self._provision(
            EnumLaneProvisioningPhase.BEFORE_ENGINE,
            request,
            receipt,
            host_ref,
            claim_row,
        )
        if fatal is not None:
            why = fatal.error or fatal.detail or fatal.status
            self.say(
                f"REMOTE-LANE-PROVISION-FAILED lane={request.lane} host={host_ref.name} step={fatal.step}: {why[:300]}"
            )
            return self._close_lane(
                request,
                receipt,
                host_ref,
                claim_row,
                engine_rc=1,
                message=f"provisioning failed at {fatal.step}: {why}",
                outcome=EnumRemoteLaneStartOutcome.START_FAILED,
            )

        # The drain state can change after the placement stood: a host can start draining while the
        # CLAIM row was written and the engine steps ran, so the state is re-read before the engine
        # starts, and the start ends as a provisioning failure does when the placed host is draining
        # or the state cannot be read (OMN-24489).
        draining = self._recheck_draining(request)
        if draining is None or host_ref.name in draining:
            outcome_word = (
                "drain-state-unreadable" if draining is None else "host-draining"
            )
            recheck = (
                f"REMOTE-LANE-DRAIN-RECHECK lane={request.lane} host={host_ref.name} "
                f"outcome={outcome_word}: no engine was started"
            )
            self.say(recheck)
            return self._close_lane(
                request,
                receipt,
                host_ref,
                claim_row,
                engine_rc=1,
                message=recheck,
                outcome=EnumRemoteLaneStartOutcome.START_FAILED,
            )

        # (4) Start.
        workdir = f"{self.settings.host_run_root.rstrip('/')}/{request.run_id}"
        if request.repo and request.sha:
            try:
                prepared = self._call(
                    EnumLaneHostOperation.PREPARE_WORKTREE,
                    prepare=ModelLanePrepareWorktreeRequest(
                        host=host_ref,
                        lane=request.lane,
                        run_id=request.run_id,
                        repo=request.repo,
                        owner=request.owner or "",
                        sha=request.sha,
                        registry_root_candidates=self.settings.registry_root_candidates,
                        timeout_seconds=self.settings.prepare_timeout_seconds,
                    ),
                ).prepare
            except ValidationError:
                # The host result model also rejects success without a path.
                if assignment is None:
                    raise
                prepared = None
            if (
                prepared is None
                or not prepared.prepared
                or (
                    assignment is not None
                    and not self.rules.checkout_is_the_runs_own(
                        prepared.workdir, self._worktree_path(request)
                    )
                )
            ):
                return self._close_lane(
                    request,
                    receipt,
                    host_ref,
                    claim_row,
                    engine_rc=1,
                    message=(
                        "worktree not prepared: invalid checkout path"
                        if prepared is None or prepared.prepared
                        else f"worktree not prepared: {prepared.error}"
                    ),
                    outcome=EnumRemoteLaneStartOutcome.START_FAILED,
                )
            workdir = prepared.workdir or workdir
        argv = (
            assigned_argv
            if assigned_argv is not None
            else self.engine_argv(request, request.brief)
        )
        started = self._call(
            EnumLaneHostOperation.START_ENGINE_DETACHED,
            start=ModelLaneStartEngineRequest(
                host=host_ref,
                lane=request.lane,
                run_id=request.run_id,
                workdir=workdir,
                engine_argv=argv,
                environment=tuple(sorted(self.settings.engine_environment.items())),
                timeout_seconds=self.settings.start_timeout_seconds,
            ),
        ).start
        assert started is not None
        if started.state == "unresolved":
            self.say(
                f"REMOTE-LANE-UNSTARTED lane={request.lane} host={host_ref.name}: the start did not settle in "
                f"{self.settings.start_timeout_seconds}s; the CLAIM stays open"
            )
            self.record_state(
                receipt,
                EnumRemoteLaneStartOutcome.START_UNRESOLVED.value,
                workdir=workdir,
            )
            return self.result(EnumRemoteLaneStartOutcome.START_UNRESOLVED, receipt)
        if started.state == "failed":
            return self._close_lane(
                request,
                receipt,
                host_ref,
                claim_row,
                engine_rc=1,
                message=f"engine did not start: {started.error}",
                outcome=EnumRemoteLaneStartOutcome.START_FAILED,
            )
        self._engine_started = True
        self.record_state(
            receipt, "running", session_id=started.session_id, workdir=workdir
        )

        # (5) Supervise.
        log: list[str] = []
        offset = 0
        deadline = (
            None
            if request.timeout_min is None
            else self._clock() + timedelta(minutes=request.timeout_min)
        )
        while True:
            tail = self._call(
                EnumLaneHostOperation.READ_LOG_TAIL,
                log_tail=ModelLaneReadLogTailRequest(
                    host=host_ref, run_id=request.run_id, offset=offset
                ),
            ).log_tail
            assert tail is not None
            if tail.lines:
                log.extend(tail.lines)
                offset = tail.next_offset
                receipt.log_lines = len(log)
                self._save(receipt)
            if self._stop_requested():
                return self._stop(request, receipt, host_ref, claim_row, log)
            ended = self._call(
                EnumLaneHostOperation.READ_ENGINE_EXIT,
                engine_exit=ModelLaneReadEngineExitRequest(
                    host=host_ref, run_id=request.run_id
                ),
            ).engine_exit
            assert ended is not None
            if not ended.running and ended.exit_code is not None:
                tail = self._call(
                    EnumLaneHostOperation.READ_LOG_TAIL,
                    log_tail=ModelLaneReadLogTailRequest(
                        host=host_ref, run_id=request.run_id, offset=offset
                    ),
                ).log_tail
                assert tail is not None
                log.extend(tail.lines)
                receipt.log_lines = len(log)
                self.record_state(receipt, "ended", engine_rc=ended.exit_code)
                # (6) Close.
                return self._close_lane(
                    request,
                    receipt,
                    host_ref,
                    claim_row,
                    engine_rc=ended.exit_code,
                    message=final_message(log),
                    outcome=EnumRemoteLaneStartOutcome.ENDED,
                    log=log,
                )
            if deadline is not None and self._clock() >= deadline:
                # The runtime limit: the engine is stopped as a stop request stops it, so the lane
                # closes only once the stop is confirmed.
                self.say(
                    f"REMOTE-LANE-TIMEOUT lane={request.lane} host={host_ref.name}: the engine ran past "
                    f"{request.timeout_min} min; stopping it"
                )
                return self._stop(request, receipt, host_ref, claim_row, log)
            self._sleep(self.settings.poll_interval_seconds)

    def _stop(
        self,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        host_ref: ModelLaneHostRef,
        claim_row: str,
        log: list[str],
    ) -> ModelRemoteLaneStartResult:
        stopped = self._call(
            EnumLaneHostOperation.STOP_ENGINE,
            stop=ModelLaneStopEngineRequest(
                host=host_ref,
                run_id=request.run_id,
                grace_seconds=self.settings.stop_grace_seconds,
            ),
        ).stop
        assert stopped is not None
        if not stopped.confirmed:
            self.say(
                f"REMOTE-LANE-STOP-REFUSED lane={request.lane} host={host_ref.name}: the engine survived the "
                f"stop ({stopped.detail}); the CLAIM stays open and no TERMINAL is written"
            )
            self.record_state(
                receipt,
                EnumRemoteLaneStartOutcome.STOP_REFUSED.value,
                error=stopped.detail,
            )
            return self.result(EnumRemoteLaneStartOutcome.STOP_REFUSED, receipt)
        return self._close_lane(
            request,
            receipt,
            host_ref,
            claim_row,
            engine_rc=stopped.exit_code if stopped.exit_code is not None else 143,
            message=final_message(log),
            outcome=EnumRemoteLaneStartOutcome.STOPPED,
            log=log,
        )

    def _write_close(
        self,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        kind: str,
        cells: list[str],
        text: str,
    ) -> tuple[str | None, bool, str | None]:
        suffix = (
            request.run_id
            if self.identity is not None
            else f"{request.lane}:{request.attempt}"
        )
        close_id = uuid.uuid5(CLAIM_NAMESPACE, f"lane-close:{suffix}")
        try:
            answer = self._append(request, close_id, kind, cells, text)
        except (OSError, ValueError):
            if self.identity is None:
                raise
            if self._lane_closed_itself(receipt):
                return None, True, None
            return None, False, "closing row unreadable"
        if isinstance(answer, EnumStartRefusalField):
            return None, False, "invalid closing row"
        row, appended = answer
        if appended.status is EnumWorkLedgerAppendStatus.ACCEPTED:
            return row, True, None
        if self.identity is not None:
            if self._lane_closed_itself(receipt):
                return row, True, None
        elif appended.status is EnumWorkLedgerAppendStatus.DUPLICATE:
            return row, True, None
        self.say(
            f"REMOTE-LANE-LEDGER-REFUSED lane={request.lane} kind={kind} rc={appended.exit_code}: {appended.message[-300:]}"
        )
        return (
            row,
            False,
            f"close not persisted ({kind} rc={appended.exit_code}): {appended.message[-400:]}",
        )

    def ledger_only_close(
        self,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        claim_row: str,
        reason: str,
    ) -> ModelRemoteLaneStartResult:
        """A claim that cannot proceed has no worktree and no host cleanup."""
        assert receipt.host is not None
        cells = [
            *self._cells(request, receipt.host),
            f"actor={request.engine}:{request.model}:remote-lane",
            f"model={request.engine}-{request.model}",
            "friction=none",
            f"closes-CLAIM={claim_row.split(' | ', 1)[0]}",
            "outcome=failed",
            "delegated=0 delegation_reason=not-attempted:unknown",
        ]
        row, durable, error = self._write_close(
            request, receipt, "TERMINAL", cells, reason
        )
        outcome = EnumRemoteLaneStartOutcome.START_FAILED
        self.say(f"REMOTE-LANE-START-FAILED lane={request.lane}: {reason}")
        self.record_state(
            receipt,
            outcome.value,
            outcome="failed",
            close_row=row,
            error=error or reason,
            final=durable,
        )
        return self.result(outcome, receipt, durable=durable)

    def _close_lane(
        self,
        request: ModelRemoteLaneStartRequest,
        receipt: ModelRemoteLaneStartReceipt,
        host_ref: ModelLaneHostRef,
        claim_row: str,
        *,
        engine_rc: int,
        message: str | None,
        outcome: EnumRemoteLaneStartOutcome,
        log: list[str] | None = None,
    ) -> ModelRemoteLaneStartResult:
        # The runner's closing steps that read the host before the closing row: stop the guard, drain its spool,
        # relay the reports, read the queued rows and the lane's changes, close out the worktrees.
        self._provision(
            EnumLaneProvisioningPhase.BEFORE_CLOSE,
            request,
            receipt,
            host_ref,
            claim_row,
        )
        decided = self._close.handle(
            ModelRemoteLaneResultRequest(
                engine_exit_code=engine_rc,
                final_message=message,
                engine=request.engine,
                engine_output=engine_events(log or []),
                brief=request.brief,
                wall_seconds=max(
                    0.0, (self._clock() - self.started_at).total_seconds()
                ),
            )
        )
        lane_outcome = (
            "stopped"
            if outcome is EnumRemoteLaneStartOutcome.STOPPED
            else decided.outcome
        )
        claim_stamp = claim_row.split(" | ", 1)[0]
        final_status = script_status(
            outcome,
            (0 if engine_rc == 0 and decided.outcome in ("done", "handed-off") else 1)
            if outcome is EnumRemoteLaneStartOutcome.ENDED
            else EXIT_CODES[outcome],
        )
        # The cells the runner script writes for this shape: the STATUS carries the script's actor,
        # the TERMINAL the lane's own actor, both the ledger's model spelling.
        lane_model = f"{request.engine}-{request.model}"
        head = self._cells(request, host_ref.name)
        status_text = f"ended status={lane_outcome} engine_rc={engine_rc}"
        if self._lane_closed_itself(receipt):
            kind = "STATUS"
            cells = [
                *head[:2],
                f"actor={self.settings.actor}",
                f"model={lane_model}",
                *head[2:],
            ]
        else:
            kind = "TERMINAL"
            cells = [
                *head[:2],
                f"actor={request.engine}:{request.model}:remote-lane",
                f"model={lane_model}",
                "friction=none",
                f"closes-CLAIM={claim_stamp}",
                f"outcome={lane_outcome}",
                *(
                    # The closeout step's own cells when it ran; otherwise the tree is left, and the row says so.
                    list(self._prov.closeout_cells)
                    or (
                        [
                            f"worktree=kept:{self._worktree_path(request)}:left on the host, no closeout step runs yet"
                        ]
                        if request.repo
                        else []
                    )
                ),
                *head[2:],
                assignment_rules.delegation_cell(decided, final_status, engine_rc),
                *(f"{k}={v}" for k, v in sorted(decided.ledger_cells.items())),
            ]
            if decided.problem:
                status_text += f"; {decided.problem}"
        row, durable, error = self._write_close(
            request,
            receipt,
            kind,
            cells,
            f"remote lane on {host_ref.name} {status_text}",
        )
        if durable:
            # Once the closing row is durable the runner holds the run directory and retains its artifacts.
            self._provision(
                EnumLaneProvisioningPhase.AFTER_CLOSE,
                request,
                receipt,
                host_ref,
                claim_row,
            )
        self.record_state(
            receipt,
            outcome.value,
            outcome=lane_outcome,
            close_row=row,
            final_message=message,
            engine_rc=engine_rc,
            final=durable,
            error=error,
        )
        exit_code = None
        if outcome is EnumRemoteLaneStartOutcome.ENDED:
            exit_code = (
                0 if engine_rc == 0 and decided.outcome in ("done", "handed-off") else 1
            )
        return self.result(outcome, receipt, exit_code, durable=durable)


__all__ = [
    "CLAIM_NAMESPACE",
    "FileReceiptSink",
    "InMemoryReceiptSink",
    "ProtocolReceiptSink",
    "RemoteLaneStartOrchestrator",
    "claim_request_id",
    "final_message",
]
