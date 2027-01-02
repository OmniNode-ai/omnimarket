# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Validate, deduplicate and append ledger rows; no bus code (OMN-20275)."""

import contextlib
import hashlib
import importlib
import logging
import re
import socket
import time
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from functools import partial
from importlib import resources
from typing import Any, Literal

import yaml
from omnibase_core.container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.enums.enum_lane_open_claim import (
    EnumLaneAction,
    EnumLanePlanAction,
    EnumLanePrepared,
    EnumLanePrior,
    EnumLaneRead,
    EnumLaneReason,
    EnumLaneSetting,
    EnumLaneStorage,
)
from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.handlers import ledger_row_grammar as grammar
from omnimarket.handlers import ledger_running_path_cell as running_path_cell
from omnimarket.handlers.ledger_fixture_row_refusal import (
    DECLARED_FIXTURE_ROW_POLICY,
    fixture_row_refusal,
)
from omnimarket.handlers.ledger_host_reads import without_worktree_disk
from omnimarket.handlers.relay_admission import (
    CoreRelayAdmission,
    load_relay_requires_rule,
    relay_admission_refusals,
    relay_rows,
)
from omnimarket.models.model_lane_open_claim import (
    ModelLaneCheck,
    ModelLaneCheckOutcome,
    ModelLaneClose,
    ModelLaneHistoryFact,
    ModelLaneLedgerRow,
    ModelLaneOpenClaimCompletionComputeRequest,
    ModelLaneOpenClaimComputeRequest,
    ModelLaneOpenClaimHistoryComputeRequest,
    ModelLaneOpenClaimPlanComputeRequest,
    ModelLaneOrder,
    ModelLanePlan,
    ModelLanePrepared,
    ModelLaneResolution,
    ModelLaneStoredRow,
)
from omnimarket.models.model_ledger_fixture_row_policy import (
    ModelLedgerFixtureRowPolicy,
)
from omnimarket.models.model_relay_admission import ModelRelayRequiresRule
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    EnumWorkLedgerAppendStatus,
    ModelAppendIfAbsentPolicy,
    ModelBusAppend,
    ModelFlipResult,
    ModelRollbackResult,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
    ModelWorkLedgerJudgeAcceptance,
    ModelWorkLedgerTerminalRefused,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.append_stage_times import (
    count_reopen,
    stage,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    load_serve_mode,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.msg_recipient_check import (
    RecipientReading,
    check_recipients,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    InMemoryLedgerAppendLock,
    LedgerLockTimeoutError,
    ProtocolLedgerAppendLock,
    ProtocolLedgerAppendRunner,
    ProtocolLedgerReader,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreConnectionLostError,
    LedgerStoreRecordError,
    LedgerStoreUnavailableError,
    ProtocolBusAcceptedSink,
    ProtocolBusLedgerJudge,
    ProtocolBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.writer_principals import (
    WriterPrincipals,
)
from omnimarket.protocols.protocol_lane_open_claim import (
    ProtocolLaneOpenClaim,
    ProtocolLaneOpenClaimCompletion,
    ProtocolLaneOpenClaimHistory,
    ProtocolLaneOpenClaimPlan,
)
from omnimarket.protocols.protocol_relay_admission import ProtocolRelayAdmission
from omnimarket.protocols.protocol_work_ledger_judge_acceptance import (
    ProtocolJudgeAcceptanceRecorder,
    ProtocolJudgeSequenceSource,
)

logger = logging.getLogger(__name__)

_ROW_START = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z \| ([^|\r\n]+) \| ")
VIA_BUS_PREFIX = "via=bus:"
_VIA_BUS_CELL = re.compile(r"(?:^| \| )via=bus:")
_REQUESTING_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_BUS_ROW_TYPES = frozenset(
    {
        "CLAIM",
        "STATUS",
        "TERMINAL",
        "HOLD",
        "RELEASE",
        "MSG",
        "ACK",
        "FRICTION",
        "CORRECTION",
        "RULING",
        "OPERATOR-CONSENT",
    }
)
_AUTHORITY_TYPES = frozenset({"RULING", "OPERATOR-CONSENT"})


_SUBJECT_KEYS = ("lane=", "from=")
#: The lane that holds the refusals of the one-open-claim rule. It is never the refused lane, so a kept
#: refusal is no row of that lane's history.
REFUSALS_LANE = "work-ledger-refusals"
RETRY_MESSAGE = (
    "handover in progress: the serve is changing where it appends and took nothing; "
    "send the same command again"
)


def _principal_stamped(line: str, principal: str, *, after_type: bool = False) -> str:
    """``line`` with ``principal=<principal>`` as a header cell (OMN-19513).

    The cell goes right after the row's subject cell (``lane=`` or ``from=``)
    when that is the first cell after the type, so ``<ts> | CLAIM | lane=x |``
    keeps the shape every ledger reader written before bus attribution greps
    for; otherwise it goes right after the type. The caller's text,
    continuations and line endings are preserved. ``after_type`` gives the
    shape rows had before OMN-19513, for recognising a replayed request."""
    cells = line.split(" | ", 3)
    if (
        not after_type
        and len(cells) == 4
        and cells[2].strip().startswith(_SUBJECT_KEYS)
    ):
        return (
            f"{cells[0]} | {cells[1]} | {cells[2]} | principal={principal} | {cells[3]}"
        )
    timestamp, row_type, rest = line.split(" | ", 2)
    return f"{timestamp} | {row_type} | principal={principal} | {rest}"


def _via_stamped(text: str, cell: str, via_cell: str) -> str:
    """``text`` with ``via=bus:<host>`` stamped after the ``req=`` cell (OMN-24205).

    For each line matching ``_ROW_START`` that has no whole pipe cell starting
    with ``via=bus:``, insert `` | <via_cell>`` immediately after the pipe cell
    ``cell`` (that is ``req=<id>``). A line that already has a ``via=bus:`` cell
    is returned unchanged. Continuation lines are unchanged.
    """
    request_cell = re.compile(r" \| " + re.escape(cell) + r"(?= \||[\r\n]|$)")
    out: list[str] = []
    for line in text.splitlines(keepends=True):
        if not _ROW_START.match(line) or _VIA_BUS_CELL.search(line):
            out.append(line)
            continue
        out.append(request_cell.sub(lambda m: f"{m.group(0)} | {via_cell}", line, 1))
    return "".join(out)


# A Protocol is the container's service key; it is never instantiated here.
LANE_OPEN_CLAIM_PROTOCOL: type[Any] = ProtocolLaneOpenClaim
# The service key of each operation the decision node's contract routes.
_LANE_OPEN_SERVICES: dict[str, type[Any]] = {
    "admit": LANE_OPEN_CLAIM_PROTOCOL,
    "plan_lane_checks": ProtocolLaneOpenClaimPlan,
    "prepare_lane_history": ProtocolLaneOpenClaimHistory,
    "complete_lane_admission": ProtocolLaneOpenClaimCompletion,
}
_DECISION_NODE = "node_lane_open_claim_compute"


def _stored_lane_open_claims() -> str | None:
    """The setting ``lane_open_claims`` of the serve's settings record; None when no record names it."""
    return load_serve_mode().lane_open_claims


def _lane_open_claim_container() -> ModelONEXContainer:
    """A container holding the one-open-claim decisions, the handlers their own node's contract names."""
    declared = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_DECISION_NODE}")
        .joinpath("contract.yaml")
        .read_text()
    )["handler_routing"]["handlers"]
    container = ModelONEXContainer()
    for entry in declared:
        handler = getattr(
            importlib.import_module(entry["handler"]["module"]),
            entry["handler"]["name"],
        )
        run_coro_sync(
            container.service_registry.register_instance(
                interface=_LANE_OPEN_SERVICES[entry["operation"]], instance=handler()
            )
        )
    return container


def _lane_row(row_id: int, row: grammar.Row | None) -> ModelLaneLedgerRow:
    """The values of one parsed row as the decisions take them; a value the row does not carry is empty."""
    return ModelLaneLedgerRow(
        row_id=row_id,
        row_type="" if row is None else row.row_type,
        lane="" if row is None else row.token("lane") or "",
        stamp="" if row is None else row.stamp,
        run="" if row is None else row.value("run") or "",
        actor="" if row is None else row.value("actor") or "",
        host="" if row is None else row.value("host") or "",
        parent_ticket="" if row is None else row.value("parent_ticket") or "",
    )


def _resolution(
    order: ModelLaneOrder,
    parsed: dict[int, grammar.Row | None],
    lane: str,
) -> ModelLaneResolution:
    """Which CLAIM each closing row of ``order`` closes, as the existing resolver of the ledger says."""
    resolver = grammar.ClaimIndex()
    claim_ids: dict[int, int] = {}
    closes: list[ModelLaneClose] = []
    for row_id in order.row_ids:
        row = parsed[row_id]
        if row is None or row.token("lane") != lane:
            continue
        if row.row_type == "CLAIM":
            resolver.fold(row)
            claim_ids[id(row)] = row_id
        elif row.row_type == "TERMINAL":
            target = resolver.closed_by(row)
            closes.append(
                ModelLaneClose(
                    closing_row_id=row_id,
                    claim_row_id=None if target is None else claim_ids[id(target)],
                )
            )
    return ModelLaneResolution(row_ids=order.row_ids, closes=tuple(closes))


class HandlerWorkLedgerAppendEffect:
    def __init__(
        self,
        runner: ProtocolLedgerAppendRunner | None = None,
        reader: ProtocolLedgerReader | None = None,
        host_name: str | None = None,
        *,
        retry_sleep_s: float = 0.1,
        sleep: Callable[[float], None] = time.sleep,
        writer_principals: Iterable[str] | None = None,
        operator_principal: str | None = None,
        writers: WriterPrincipals | None = None,
        append_lock: ProtocolLedgerAppendLock | None = None,
        append_if_absent: ModelAppendIfAbsentPolicy | None = None,
        relay_admission: ProtocolRelayAdmission | None = None,
        relay_rule: ModelRelayRequiresRule | None = None,
        fixture_policy: ModelLedgerFixtureRowPolicy = DECLARED_FIXTURE_ROW_POLICY,
        acceptance_recorder: ProtocolJudgeAcceptanceRecorder | None = None,
        sequence_source: ProtocolJudgeSequenceSource | None = None,
        fence: LedgerFlipFence | None = None,
        bus_store: ProtocolBusLedgerStore | None = None,
        bus_judge: ProtocolBusLedgerJudge | None = None,
        bus_accepted: ProtocolBusAcceptedSink | None = None,
    ) -> None:
        # OMN-23154: the fence says where an accepted row lands. A handler given none stays on the file.
        self._fence = fence if fence is not None else LedgerFlipFence()
        self._bus_store = bus_store
        # OMN-19609: on the database the file judge is not called, so the database judges; a handler with
        # no judge bound refuses to flip and never lands an unjudged row.
        self._bus_judge = bus_judge
        self._bus_accepted = bus_accepted
        # OMN-28694: the decision is asked through its protocol from the container, built on first use unless
        # one is bound; the setting is read from the settings record when a CLAIM it concerns arrives.
        self._container: ModelONEXContainer | None = None
        self._lane_open_setting: Callable[[], str | None] = _stored_lane_open_claims
        self._flip_file_sha256: str | None = None
        # Accepted requests whose row events did not reach the sink; the handover drains them (OMN-19609).
        self._unpublished: list[ModelBusAppend] = []
        # OMN-23152: the judge records each row it accepts, with the sequence it gave, so the emit
        # gate can refuse a row the judge never saw. A bare construction records nothing.
        self._acceptance_recorder = acceptance_recorder
        self._sequence_source = sequence_source
        self._runner = runner
        self._relay_admission = relay_admission or CoreRelayAdmission()
        self._relay_rule = relay_rule or load_relay_requires_rule()
        self._fixture_policy = fixture_policy
        self._reader = reader
        # The runtime boot resolver constructs a declared handler from injectable
        # params alone; the serve command supplies the real runner and reader, and
        # a bare construction refuses to append rather than guess a ledger.
        self._host = host_name or socket.gethostname().split(".", 1)[0]
        self._retry_sleep_s = retry_sleep_s
        self._sleep = sleep
        # The operator principal is a known writer too: the serve process appends
        # the lab and delegation terminals it mirrors as that principal. The set is a
        # collaborator the serve can replace; a handler given none builds its own.
        self._operator_principal = operator_principal
        # The check-then-append step runs under this lock (OMN-22185). The serve gives
        # a flock beside the ledger; a bare construction gets the in-process adapter.
        self._append_lock: ProtocolLedgerAppendLock = (
            append_lock if append_lock is not None else InMemoryLedgerAppendLock()
        )
        # The contract's append_if_absent section; without it a request naming a row id
        # is refused, so no name or suffix lives in this module.
        self._append_if_absent = append_if_absent
        self._writers = (
            writers
            if writers is not None
            else WriterPrincipals(writer_principals or (), operator_principal)
        )

    @property
    def writers(self) -> WriterPrincipals:
        """The known writers; the serve process replaces them when the overlay changes (OMN-21622)."""
        return self._writers

    @property
    def handler_type(self) -> Literal["NODE_HANDLER"]:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> Literal["EFFECT"]:
        return "EFFECT"

    @property
    def host_name(self) -> str:
        return self._host

    def _require_runner(self) -> ProtocolLedgerAppendRunner:
        if self._runner is None:
            raise RuntimeError("work-ledger append handler has no append runner")
        return self._runner

    def _require_reader(self) -> ProtocolLedgerReader:
        if self._reader is None:
            raise RuntimeError("work-ledger append handler has no ledger reader")
        return self._reader

    @property
    def mode(self) -> EnumLedgerAppendMode:
        return self._fence.mode

    def bind_bus(
        self,
        store: ProtocolBusLedgerStore,
        judge: ProtocolBusLedgerJudge,
        accepted: ProtocolBusAcceptedSink | None = None,
    ) -> None:
        """Bind the database the serve appends to after a flip, its judge and the sink of accepted rows.

        The serve binds them only when the settings store first selects the database, so a serve on the
        file never reads the database on its write path."""
        with self._append_lock.hold():
            self._bus_store = store
            self._bus_judge = judge
            self._bus_accepted = accepted

    def bind_lane_open_claim(
        self,
        container: ModelONEXContainer,
        setting: Callable[[], str | None],
    ) -> None:
        """The container that holds the decision, and where the setting ``lane_open_claims`` is read (OMN-28694)."""
        self._container = container
        self._lane_open_setting = setting

    def _lane_open_service(self, key: type[Any]) -> Any:
        if self._container is None:
            self._container = _lane_open_claim_container()
        return self._container.get_service(key)

    def _lane_open_plan(
        self,
        rows: tuple[ModelLaneLedgerRow, ...],
        setting: EnumLaneSetting,
        storage: EnumLaneStorage,
        prior: EnumLanePrior,
    ) -> ModelLanePlan:
        planner: ProtocolLaneOpenClaimPlan = self._lane_open_service(
            ProtocolLaneOpenClaimPlan
        )
        return planner.handle(
            ModelLaneOpenClaimPlanComputeRequest(
                rows=rows, setting=setting, storage=storage, prior=prior
            )
        ).plan_lane_checks

    def _read_lane_setting(self) -> EnumLaneSetting:
        """What is known of the setting; a read or conversion that fails in any way says unread, never stops."""
        try:
            value = self._lane_open_setting()
            return EnumLaneSetting.ABSENT if value is None else EnumLaneSetting(value)
        except Exception as exc:
            # The class only: the text of a settings error can carry deployment facts.
            logger.warning(
                "work-ledger: lane_open_claims could not be read: %s",
                type(exc).__name__,
            )
            return EnumLaneSetting.UNREAD

    def _lane_open(
        self,
        stamped_rows: str,
        cell: str,
        storage: EnumLaneStorage,
        refused: str | None,
    ) -> tuple[str | None, str, grammar.Row | None]:
        """The refusal of the request, or None, what an accepted answer adds, and the CLAIM that another
        open CLAIM of its lane refused (OMN-28694).

        Called under the append step's lock. ``refused`` is what the step's judge already answered.
        Every choice is a decision of the node; this reads, resolves and forwards."""
        parsed: dict[int, grammar.Row | None] = {
            index: grammar.parse_row(block[0])
            for index, block in enumerate(_request_blocks(stamped_rows, cell))
        }
        rows = tuple(_lane_row(row_id, row) for row_id, row in parsed.items())
        # The container is not built for a request with no CLAIM: building it opens a socket.
        if not any(row.row_type == "CLAIM" for row in rows):
            return refused, "", None
        prior = EnumLanePrior.NONE if refused is None else EnumLanePrior.REFUSED
        plan = self._lane_open_plan(rows, EnumLaneSetting.NOT_READ, storage, prior)
        if (plan.action, plan.reason) == (
            EnumLanePlanAction.READ_SETTING,
            EnumLaneReason.NONE,
        ):
            plan = self._lane_open_plan(rows, self._read_lane_setting(), storage, prior)
        # One line for each answer this caller can be given; any other answer is a fault of the step.
        match (plan.action, plan.reason):
            case (EnumLanePlanAction.CHECK, EnumLaneReason.NONE):
                refusal, claim_id = self._judge_lanes(plan.checks, parsed, rows)
                return refusal, "", None if claim_id is None else parsed[claim_id]
            case (
                EnumLanePlanAction.BYPASS,
                EnumLaneReason.NO_CLAIM_ASKED
                | EnumLaneReason.RULE_OFF
                | EnumLaneReason.SETTING_UNREAD
                | EnumLaneReason.NOT_JUDGED_HERE,
            ):
                stated = plan.stated_reason.value if plan.stated_reason else ""
                return refused, stated, None
            case (
                EnumLanePlanAction.REFUSE,
                EnumLaneReason.PRIOR_REFUSAL,
            ) if refused is not None:
                return refused, "", None
            case unknown:
                raise RuntimeError(f"lane-open: no line for the plan answer {unknown}")

    def _judge_lanes(
        self,
        checks: tuple[ModelLaneCheck, ...],
        parsed: dict[int, grammar.Row | None],
        rows: tuple[ModelLaneLedgerRow, ...],
    ) -> tuple[str | None, int | None]:
        """Ask for each planned check until the completion decision needs no further read.

        Gives the refusal, and the row id of the CLAIM only when an open CLAIM is the reason: a history
        that could not be read is no judgement, so its request may be asked again."""
        known: dict[int, ModelLaneLedgerRow] = {row.row_id: row for row in rows}
        outcomes: list[ModelLaneCheckOutcome] = []
        unavailable: LedgerStoreUnavailableError | None = None
        for check in checks:
            facts: tuple[ModelLaneHistoryFact, ...] = ()
            read = EnumLaneRead.READ
            try:
                facts = self._require_bus_store().lane_history((check.lane,))
            except LedgerStoreConnectionLostError:
                # The step runs again from its lookup on a new connection.
                raise
            except LedgerStoreUnavailableError as exc:
                unavailable, read = exc, EnumLaneRead.UNAVAILABLE
            except LedgerStoreRecordError:
                logger.exception(
                    "work-ledger lane=%s: its history could not be read", check.lane
                )
                read = EnumLaneRead.FAILED
            stored: list[ModelLaneStoredRow] = []
            for fact in facts:
                row_id = len(known)
                parsed[row_id] = grammar.parse_row(fact.text.split("\n", 1)[0])
                known[row_id] = _lane_row(row_id, parsed[row_id])
                stored.append(ModelLaneStoredRow(fact=fact, row=known[row_id]))
            earlier = tuple(known[row_id] for row_id in check.earlier_row_ids)
            prepared = self._prepare_lane(check, tuple(stored), earlier, read, ())
            if prepared.state is EnumLanePrepared.RESOLVE:
                resolved = tuple(
                    _resolution(order, parsed, check.lane) for order in prepared.orders
                )
                prepared = self._prepare_lane(
                    check, tuple(stored), earlier, read, resolved
                )
            decision: ProtocolLaneOpenClaim = self._lane_open_service(
                LANE_OPEN_CLAIM_PROTOCOL
            )
            outcomes.append(
                ModelLaneCheckOutcome(
                    lane=check.lane,
                    asked_run=check.asked_run,
                    state=prepared.state,
                    orders=prepared.orders,
                    answers=tuple(
                        decision.handle(
                            ModelLaneOpenClaimComputeRequest(facts=admission)
                        ).admit
                        for admission in prepared.admissions
                    ),
                )
            )
            completion: ProtocolLaneOpenClaimCompletion = self._lane_open_service(
                ProtocolLaneOpenClaimCompletion
            )
            done = completion.handle(
                ModelLaneOpenClaimCompletionComputeRequest(
                    planned=len(checks),
                    outcomes=tuple(outcomes),
                    rows=tuple(known.values()),
                )
            ).complete_lane_admission
            match (done.action, done.reason):
                case (EnumLaneAction.READ_NEXT, EnumLaneReason.NONE):
                    continue
                case (EnumLaneAction.ACCEPT, EnumLaneReason.NONE):
                    return None, None
                case (EnumLaneAction.REFUSE, EnumLaneReason.HISTORY_UNREAD):
                    return (
                        f"lane-open-unread: the history of lane={done.lane} could not be read; nothing was written",
                        None,
                    )
                case (EnumLaneAction.REFUSE, EnumLaneReason.OPEN_CLAIM):
                    named = "; ".join(
                        f"run={claim.run} host={claim.host} at={claim.stamp}"
                        for claim in done.claims
                    )
                    # The receipt keeps the end of a long message, so the word and the lane stand last.
                    return (
                        _one_cell(
                            (f"{named} are open; " if named else "")
                            + f"lane-open: lane={done.lane} has {done.open_count} open runner CLAIM(s); no CLAIM was written"
                        ),
                        check.row_id,
                    )
                case (
                    EnumLaneAction.RETRY,
                    EnumLaneReason.STORE_UNAVAILABLE,
                ) if unavailable is not None:
                    # The step's own handling of an unavailable database answers it.
                    raise unavailable
                case unknown:
                    raise RuntimeError(
                        f"lane-open: no line for the completion answer {unknown}"
                    )
        raise RuntimeError("lane-open: no line for checks that ended without an answer")

    def _prepare_lane(
        self,
        check: ModelLaneCheck,
        stored: tuple[ModelLaneStoredRow, ...],
        earlier: tuple[ModelLaneLedgerRow, ...],
        read: EnumLaneRead,
        resolved: tuple[ModelLaneResolution, ...],
    ) -> ModelLanePrepared:
        history: ProtocolLaneOpenClaimHistory = self._lane_open_service(
            ProtocolLaneOpenClaimHistory
        )
        return history.handle(
            ModelLaneOpenClaimHistoryComputeRequest(
                stored=stored,
                earlier=earlier,
                lane=check.lane,
                asked_run=check.asked_run,
                read=read,
                resolved=resolved,
            )
        ).prepare_lane_history

    def handle(
        self,
        request: ModelWorkLedgerAppendRequest,
        *,
        writer_principal: str | None = None,
    ) -> ModelWorkLedgerAppendReceipt:
        started = time.monotonic()
        with self._fence.admit() as mode:
            if mode is EnumLedgerAppendMode.FENCED:
                # OMN-23154: the handover answers a new command with a retry receipt and takes nothing.
                return ModelWorkLedgerAppendReceipt(
                    request_id=request.request_id,
                    status=EnumWorkLedgerAppendStatus.RETRY,
                    exit_code=75,
                    message=RETRY_MESSAGE,
                    ledger_lines=[],
                    ledger_host=self.host_name,
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            return self._handle_admitted(
                request, writer_principal=writer_principal, mode=mode, started=started
            )

    def _handle_admitted(
        self,
        request: ModelWorkLedgerAppendRequest,
        *,
        writer_principal: str | None,
        mode: EnumLedgerAppendMode,
        started: float,
    ) -> ModelWorkLedgerAppendReceipt:
        authenticated_principal: str | None = None

        def receipt(
            status: EnumWorkLedgerAppendStatus,
            code: int,
            message: str,
            lines: list[int] | None = None,
            seq: int | None = None,
        ) -> ModelWorkLedgerAppendReceipt:
            return ModelWorkLedgerAppendReceipt(
                request_id=request.request_id,
                status=status,
                exit_code=code,
                message=message[-2000:],
                ledger_lines=lines or [],
                ledger_host=self.host_name,
                duration_ms=int((time.monotonic() - started) * 1000),
                principal=authenticated_principal,
                ledger_seq=seq,
            )

        if writer_principal is None:
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                "unattributed: no broker principal produced this command; publish on your principal's writer topic",
            )
        if writer_principal not in self._writers:
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                f"unknown writer principal {writer_principal}",
            )
        authenticated_principal = writer_principal

        rows: list[str] = []
        invalid_continuation = False
        for line in request.rows.splitlines():
            match = _ROW_START.match(line)
            if match:
                rows.append(match[1])
            elif line.strip() and (
                not rows
                or not line.startswith((" ", "\t"))
                or _ROW_START.match(line.lstrip())
            ):
                invalid_continuation = True
        if not rows:
            return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, "no ledger row")
        if invalid_continuation:
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                "non-row text must be an indented continuation, not a ledger row",
            )
        if any(row_type not in _BUS_ROW_TYPES for row_type in rows):
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED, 65, "unknown ledger row type"
            )
        relay_refusals = relay_admission_refusals(
            relay_rows(request.rows), self._relay_admission, self._relay_rule
        )
        if relay_refusals:
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                "\n".join((*relay_refusals, self._relay_rule.fix)),
            )
        # OMN-24535: a TERMINAL that confirms work names the running path (the grammar's own rule, one
        # source); refused here in file and bus mode alike, before the lock, with nothing appended.
        from_stamp = running_path_cell.enforced_from()
        row_number = 0
        for line in request.rows.splitlines():
            if not _ROW_START.match(line):
                continue
            row_number += 1
            running_refusal = grammar.running_path_refusal(line, from_stamp)
            if running_refusal is not None:
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    f"row {row_number}: {running_refusal}",
                )
        # OMN-28426: a test fixture row is refused before the lock (the rule is its own module).
        fixture_refusal = fixture_row_refusal(
            request.rows, authenticated_principal, self._fixture_policy
        )
        if fixture_refusal is not None:
            return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, fixture_refusal)
        if any(row_type in _AUTHORITY_TYPES for row_type in rows) and (
            authenticated_principal != self._operator_principal
        ):
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                "RULING and OPERATOR-CONSENT require the configured operator principal",
            )
        id_cell: str | None = None
        if request.append_if_absent_row_id is not None:
            if self._append_if_absent is None:
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    "append_if_absent is not configured on this ledger host: "
                    "the contract's append_if_absent policy was not given to the handler",
                )
            id_cell = f"{self._append_if_absent.row_id_cell}={request.append_if_absent_row_id}"
            if len(rows) != 1 or not _request_lines(request.rows, id_cell):
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    f"append_if_absent takes exactly one row carrying the whole pipe cell {id_cell}",
                )
        if not _REQUESTING_HOST.match(request.requesting_host):
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                "requesting_host cannot be stamped as a via cell",
            )
        cell = f"req={request.request_id}"
        via_cell = VIA_BUS_PREFIX + request.requesting_host
        stamped_lines = request.rows.splitlines(keepends=True)
        legacy_lines = list(stamped_lines)
        row_index = 0
        for line_index, line in enumerate(stamped_lines):
            if not _ROW_START.match(line):
                continue
            row_index += 1
            # The local grammar splits on every pipe and strips each cell.
            # Authenticate the same cells so unspaced pipes cannot hide a
            # second principal from this boundary.
            fields = [field.strip() for field in line.rstrip("\r\n").split("|")]
            if not _request_lines(line, cell):
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    f"row {row_index} ({fields[1]}) must carry the whole pipe cell {cell}",
                )
            principals = [
                field for field in fields[2:] if field.startswith("principal=")
            ]
            if principals and principals != [f"principal={authenticated_principal}"]:
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    "row principal conflicts with authenticated principal",
                )
            if principals and fields[-1].strip().startswith("principal="):
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    "principal must be a header cell before row text",
                )
            if not principals:
                stamped_lines[line_index] = _principal_stamped(
                    line, authenticated_principal
                )
                legacy_lines[line_index] = _principal_stamped(
                    line, authenticated_principal, after_type=True
                )
        unstamped_rows = "".join(stamped_lines)
        unstamped_legacy = "".join(legacy_lines)
        stamped_rows = _via_stamped(unstamped_rows, cell, via_cell)
        legacy_with_via = _via_stamped(unstamped_legacy, cell, via_cell)
        # What the database holds for this request; its row events go out once both locks are free.
        held_rows: list[ModelBusAppend] = []
        locked = (
            partial(self._append_bus_locked, held_rows)
            if mode is EnumLedgerAppendMode.BUS
            else self._append_locked
        )

        # OMN-21090: read before the locks, so a failed read spoils no transaction; the refusal is applied
        # after the duplicate checks, so a redelivered request keeps its first answer.
        recipients = check_recipients(request.rows, partial(self._recipient_rows, mode))

        def step() -> ModelWorkLedgerAppendReceipt:
            # OMN-19609: another host may serve this ledger too. On the database the step is taken under the
            # database's lock as well, so the two never judge and append at the same time.
            ledger_held = (
                self._require_bus_store().exclusive()
                if mode is EnumLedgerAppendMode.BUS
                else contextlib.nullcontext()
            )
            with self._append_lock.hold(), ledger_held:
                return locked(
                    recipients,
                    request,
                    receipt,
                    rows,
                    cell,
                    id_cell,
                    stamped_rows,
                    (legacy_with_via, unstamped_rows, unstamped_legacy),
                )

        try:
            try:
                answer = step()
            except LedgerStoreConnectionLostError as exc:
                # OMN-20275: the dropped connection took its transaction and the lock with it, so the step runs
                # again from the lookup: rows whose commit did land answer duplicate, and none is written twice.
                logger.warning(
                    "work-ledger request %s: the database connection dropped (%s); opening it once more",
                    request.request_id,
                    exc,
                )
                count_reopen()
                held_rows.clear()
                answer = step()
            with stage("hand_on"):
                for held in held_rows:
                    self._hand_on(held)
            return answer
        except LedgerLockTimeoutError as exc:
            return receipt(EnumWorkLedgerAppendStatus.ERROR, 75, str(exc))
        except LedgerStoreUnavailableError as exc:
            # OMN-19609: the database is the ledger and it did not answer. The writer sends the same request
            # again; one whose commit was cut off is found by its request id, so the row lands once.
            return receipt(
                EnumWorkLedgerAppendStatus.RETRY,
                75,
                f"the ledger database did not answer ({exc}); send the same command again",
            )

    def _recipient_rows(self, mode: EnumLedgerAppendMode, lanes: Sequence[str]) -> str:
        """The rows that say whether ``lanes`` have ended, from wherever this serve judges."""
        if mode is EnumLedgerAppendMode.BUS:
            history = self._require_bus_store().lane_history(lanes)
            return "".join(row.text + "\n" for row in history)
        return self._require_reader().read_text()

    def _append_locked(
        self,
        recipients: RecipientReading,
        request: ModelWorkLedgerAppendRequest,
        receipt: Callable[..., ModelWorkLedgerAppendReceipt],
        rows: list[str],
        cell: str,
        id_cell: str | None,
        stamped_rows: str,
        earlier_renderings: tuple[str, ...],
    ) -> ModelWorkLedgerAppendReceipt:
        """The check-then-append step; the caller holds the append lock."""
        if self._bus_store is not None:
            # After a rollback the bus still holds rows the file never got: a request it landed is
            # answered, never appended to the file a second time (OMN-23154).
            # The file holds every one of those rows (the rollback exports them first), so a database that
            # does not answer never stops the file judge.
            try:
                held = self._bus_store.lookup(request.request_id)
            except LedgerStoreUnavailableError:
                logger.warning(
                    "work-ledger request %s: the database did not answer; judged on the file alone",
                    request.request_id,
                )
                held = None
            if held is not None:
                return self._bus_duplicate(
                    request, receipt, cell, stamped_rows, earlier_renderings, held
                )
        landed_receipt = self._landed_in_file(
            request, receipt, rows, cell, stamped_rows, earlier_renderings
        )
        if landed_receipt is not None:
            return landed_receipt
        if id_cell is not None:
            present = _request_lines(self._require_reader().read_text(), id_cell)
            if present:
                return receipt(
                    EnumWorkLedgerAppendStatus.ALREADY_PRESENT,
                    0,
                    f"already present: a row carries {id_cell}",
                    present,
                )
        if recipients.refusal is not None:
            return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, recipients.refusal)
        lane_open, not_judged, _ = self._lane_open(
            stamped_rows, cell, EnumLaneStorage.FILE, None
        )
        if lane_open is not None:
            return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, lane_open)
        for attempt in range(3):
            result = self._require_runner().append(stamped_rows)
            if result.exit_code != 75 or attempt == 2:
                break
            self._sleep(self._retry_sleep_s)
        tail = result.stderr or result.stdout
        landed = _request_lines(self._require_reader().read_text(), cell)
        if result.exit_code == 0 or len(landed) == len(rows):
            # A non-zero exit after the rows landed (the stranded-clone signal, 78)
            # still appended them: the receipt says accepted and carries the text.
            self._record_acceptance(request, stamped_rows, cell)
            message = "\n".join(
                part for part in (tail, recipients.note, not_judged) if part
            )
            return receipt(EnumWorkLedgerAppendStatus.ACCEPTED, 0, message, landed)
        status = (
            EnumWorkLedgerAppendStatus.REFUSED
            if result.exit_code == 65
            else EnumWorkLedgerAppendStatus.ERROR
        )
        return receipt(status, result.exit_code, tail)

    def _landed_in_file(
        self,
        request: ModelWorkLedgerAppendRequest,
        receipt: Callable[..., ModelWorkLedgerAppendReceipt],
        rows: list[str],
        cell: str,
        stamped_rows: str,
        earlier_renderings: tuple[str, ...],
    ) -> ModelWorkLedgerAppendReceipt | None:
        """The receipt for a request whose rows are already in the file, or None when none are."""
        # Every row of one request carries the same req= cell, so the request is
        # complete only when all of them are on the ledger. A partial count is an
        # error a person must reconcile, never a silent duplicate (model review,
        # the ledger bus append model's REVIEW.md).
        text = self._file_text()
        landed = _request_lines(text, cell)
        if len(landed) == len(rows):
            existing_rows = _request_blocks(text, cell)
            requested_rows = _request_blocks(stamped_rows, cell)
            # A request that landed before OMN-19513 carries principal= right
            # after the type; its replay is the same request, not a conflict.
            # A request that landed before OMN-24205 has no via=bus: cell; its
            # replay is the same request, not a conflict.
            if existing_rows not in (
                requested_rows,
                *(_request_blocks(rendering, cell) for rendering in earlier_renderings),
            ):
                return receipt(
                    EnumWorkLedgerAppendStatus.REFUSED,
                    65,
                    f"request id {request.request_id} already belongs to different rows or principal: "
                    f"ledger digest {blocks_digest(existing_rows)}, request digest {blocks_digest(requested_rows)}",
                )
            # A redelivered request is answered, and its rows stay accepted after a restart.
            self._record_acceptance(request, stamped_rows, cell)
            return receipt(
                EnumWorkLedgerAppendStatus.DUPLICATE, 0, "already appended", landed
            )
        if landed:
            return receipt(
                EnumWorkLedgerAppendStatus.ERROR,
                70,
                f"partial append: {len(landed)} of {len(rows)} rows carrying {cell} are "
                "on the ledger; reconcile by hand before the request is retried",
                landed,
            )
        return None

    def _file_text(self) -> str:
        """The file's text; after the flip a file that is gone reads as empty and is never created."""
        try:
            return self._require_reader().read_text()
        except FileNotFoundError:
            if self._fence.mode is EnumLedgerAppendMode.FILE:
                raise
            return ""

    def _require_bus_store(self) -> ProtocolBusLedgerStore:
        if self._bus_store is None:
            raise RuntimeError("work-ledger append handler has no bus ledger store")
        return self._bus_store

    def _bus_duplicate(
        self,
        request: ModelWorkLedgerAppendRequest,
        receipt: Callable[..., ModelWorkLedgerAppendReceipt],
        cell: str,
        stamped_rows: str,
        earlier_renderings: tuple[str, ...],
        held: ModelBusAppend,
    ) -> ModelWorkLedgerAppendReceipt:
        held_blocks = _request_blocks(held.rows, cell)
        if held_blocks not in (
            _request_blocks(stamped_rows, cell),
            *(_request_blocks(rendering, cell) for rendering in earlier_renderings),
        ):
            return receipt(
                EnumWorkLedgerAppendStatus.REFUSED,
                65,
                f"request id {request.request_id} already belongs to different rows or principal: "
                f"ledger digest {blocks_digest(held_blocks)}, "
                f"request digest {blocks_digest(_request_blocks(stamped_rows, cell))}",
            )
        return receipt(
            EnumWorkLedgerAppendStatus.DUPLICATE,
            0,
            "already appended",
            seq=held.ledger_seqs[0],
        )

    def _append_bus_locked(
        self,
        held_rows: list[ModelBusAppend],
        recipients: RecipientReading,
        request: ModelWorkLedgerAppendRequest,
        receipt: Callable[..., ModelWorkLedgerAppendReceipt],
        rows: list[str],
        cell: str,
        id_cell: str | None,
        stamped_rows: str,
        earlier_renderings: tuple[str, ...],
    ) -> ModelWorkLedgerAppendReceipt:
        """After the flip: the rows land on the bus store with a ledger_seq and the file is only read.

        ``held_rows`` takes what the store holds for the request, landed now or before."""
        store = self._require_bus_store()
        held = store.lookup(request.request_id)
        if held is not None:
            told = _kept_refusal(
                held.rows, blocks_digest(_request_blocks(stamped_rows, cell))
            )
            if told is not None:
                held_rows.append(held)
                return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, told)
            answer = self._bus_duplicate(
                request, receipt, cell, stamped_rows, earlier_renderings, held
            )
            if answer.status is EnumWorkLedgerAppendStatus.DUPLICATE:
                # The serve that landed these rows may have died before it handed them on (OMN-19609). Its events
                # are keyed by row, so handing them on twice changes nothing and not at all loses them.
                held_rows.append(held)
            return answer
        # A request the file took before the flip is answered from the file, never landed twice.
        landed_receipt = self._landed_in_file(
            request, receipt, rows, cell, stamped_rows, earlier_renderings
        )
        if landed_receipt is not None:
            return landed_receipt
        if id_cell is not None:
            present = _request_lines(self._file_text(), id_cell)
            if present or store.holds_cell(id_cell):
                return receipt(
                    EnumWorkLedgerAppendStatus.ALREADY_PRESENT,
                    0,
                    f"already present: a row carries {id_cell}",
                    present,
                )
        if recipients.refusal is not None:
            return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, recipients.refusal)
        judge = self._bus_judge
        if judge is None:
            return receipt(
                EnumWorkLedgerAppendStatus.ERROR,
                70,
                "the serve stands on the database with no judge bound; nothing was written",
            )
        # OMN-20275: another host's worktree is not on this disk, so this host's cannot answer for it.
        with (
            (
                contextlib.nullcontext()
                if request.requesting_host == self.host_name
                else without_worktree_disk()
            ),
            stage("judge"),
        ):
            refusal = judge.refusal(stamped_rows)
        refusal, not_judged, refused_claim = self._lane_open(
            stamped_rows, cell, EnumLaneStorage.DATABASE, refusal
        )
        if refusal is not None:
            if refused_claim is not None:
                # Kept in the same step: a repeat after the holder's closing row gets the same no, for as long as
                # the store finds the request (the database looks through its newest REQUEST_LOOKUP_ROWS rows).
                digest = blocks_digest(_request_blocks(stamped_rows, cell))
                kept = refusal_row(refused_claim, digest, cell, refusal)
                held_rows.append(store.append(request.request_id, 1, kept))
            return receipt(EnumWorkLedgerAppendStatus.REFUSED, 65, refusal)
        landed = store.append(request.request_id, len(rows), stamped_rows)
        self._record_bus_acceptance(request, stamped_rows, cell, landed)
        held_rows.append(landed)
        return receipt(
            EnumWorkLedgerAppendStatus.ACCEPTED,
            0,
            "\n".join(part for part in (recipients.note, not_judged) if part),
            seq=landed.ledger_seqs[0],
        )

    def _hand_on(self, landed: ModelBusAppend) -> None:
        """Give the accepted rows to the sink of row events, when one is bound."""
        if self._bus_accepted is None:
            return
        try:
            self._bus_accepted.accepted(landed)
        except (
            Exception
        ):  # the database holds the row; the handover drains it through fence_seq
            self._unpublished.append(landed)
            logger.exception(
                "work-ledger request %s: accepted rows not handed on", landed.request_id
            )

    def _record_bus_acceptance(
        self,
        request: ModelWorkLedgerAppendRequest,
        stamped_rows: str,
        cell: str,
        landed: ModelBusAppend,
    ) -> None:
        """One acceptance per row, with the sequence the bus store gave it."""
        if self._acceptance_recorder is None:
            return
        for block, seq in zip(
            _request_blocks(stamped_rows, cell), landed.ledger_seqs, strict=True
        ):
            self._acceptance_recorder.record(
                ModelWorkLedgerJudgeAcceptance(
                    row_id=work_ledger_row_id("\n".join(block).strip()),
                    ledger_seq=seq,
                    request_id=request.request_id,
                )
            )

    def flip_to_bus(
        self,
        drain_timeout_s: float,
        *,
        handover_check: Callable[[str | None], str | None] | None = None,
        commit: Callable[[int], None] | None = None,
    ) -> ModelFlipResult:
        """Fence new commands, wait for every in-flight append, then take the bus.

        A command that arrives meanwhile gets a retry receipt. When the in-flight appends do not drain
        within ``drain_timeout_s`` the handler goes back to where it began and nothing has changed.
        ``handover_check`` reads the drained file's text and names why the database cannot take over
        (a row of the file it does not hold), or None; a reason keeps the serve on the file. ``commit``
        runs once every check has passed, still fenced, with ``fence_seq``: it makes the database the
        authority on disk (the export watermark). Until it returns the file is the authority."""
        if self._bus_store is None or self._bus_judge is None:
            return ModelFlipResult(
                flipped=False,
                mode=self._fence.mode,
                reason=(
                    "no bus ledger store and judge are bound, so the serve keeps appending to the file"
                ),
                in_flight_at_start=self._fence.in_flight,
            )
        prior, in_flight = self._fence.begin_handover()
        if prior is EnumLedgerAppendMode.BUS:
            self._fence.settle(EnumLedgerAppendMode.BUS)
            return ModelFlipResult(
                flipped=True,
                mode=EnumLedgerAppendMode.BUS,
                reason="already on the bus",
                in_flight_at_start=in_flight,
                file_sha256=self._flip_file_sha256,
            )
        if not self._fence.wait_drained(drain_timeout_s):
            self._fence.settle(prior)
            return ModelFlipResult(
                flipped=False,
                mode=prior,
                reason=f"in-flight appends did not drain within {drain_timeout_s}s; the serve stays on the file",
                in_flight_at_start=in_flight,
            )
        text = self._file_text_or_none()
        if handover_check is not None:
            why = handover_check(text)
            if why is not None:
                self._fence.settle(prior)
                return ModelFlipResult(
                    flipped=False,
                    mode=prior,
                    reason=f"handover refused, the serve stays on the file: {why}",
                    in_flight_at_start=in_flight,
                )

        # Nothing is in flight and the file's rows are in the table: its highest committed ledger_seq is final.
        fence_seq = self._bus_store.committed_head()
        refusal = self._drain_outbox_through(fence_seq) or self._last_row_refusal(
            text, fence_seq
        )
        if refusal is not None:
            self._fence.settle(prior)
            return ModelFlipResult(
                flipped=False,
                mode=prior,
                reason=f"handover refused, the serve stays on the file: {refusal}",
                in_flight_at_start=in_flight,
                fence_seq=fence_seq,
            )
        if commit is not None:
            try:
                commit(fence_seq)
            except Exception as exc:
                self._fence.settle(prior)
                return ModelFlipResult(
                    flipped=False,
                    mode=prior,
                    reason=(
                        "handover refused, the serve stays on the file: the export watermark was not "
                        f"written ({type(exc).__name__}: {exc})"
                    ),
                    in_flight_at_start=in_flight,
                    fence_seq=fence_seq,
                )
        drained = self._drained
        self._flip_file_sha256 = (
            None if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()
        )
        self._fence.settle(EnumLedgerAppendMode.BUS)
        return ModelFlipResult(
            flipped=True,
            mode=EnumLedgerAppendMode.BUS,
            reason="drained; new appends land on the bus",
            in_flight_at_start=in_flight,
            file_sha256=self._flip_file_sha256,
            fence_seq=fence_seq,
            outbox_drained=drained,
        )

    def hold_for_bus(self) -> None:
        """Fence a serve that starts on a ledger the database already owns (OMN-19609).

        The export watermark beside the file says the authority moved. Until the database is bound again
        every command gets the retry receipt, so none is judged on the file or refused by the export."""
        self._fence.begin_handover()

    def resume_on_bus(self) -> None:
        """Lift ``hold_for_bus`` onto the database; the file is not compared, since it only lags behind."""
        if self._bus_store is None or self._bus_judge is None:
            raise RuntimeError("no bus ledger store and judge are bound")
        self._bus_store.committed_head()
        self._fence.settle(EnumLedgerAppendMode.BUS)

    _drained = 0

    def _drain_outbox_through(self, fence_seq: int) -> str | None:
        """Publish every accepted request at or below ``fence_seq`` that the sink has not got; a reason or None."""
        self._drained = 0
        pending = [u for u in self._unpublished if max(u.ledger_seqs) <= fence_seq]
        if pending and self._bus_accepted is None:
            return f"{len(pending)} accepted request(s) are unpublished and no sink is bound to drain them"
        for landed in pending:
            assert self._bus_accepted is not None
            try:
                self._bus_accepted.accepted(landed)
            except Exception as exc:
                return (
                    f"the outbox did not drain through fence_seq {fence_seq}: request "
                    f"{landed.request_id} is unpublished ({type(exc).__name__})"
                )
            self._unpublished.remove(landed)
            self._drained += 1
        return None

    def _last_row_refusal(self, text: str | None, fence_seq: int) -> str | None:
        """The file's last row and the table's row at fence_seq must be the same row."""
        if text is None or fence_seq == 0 or self._bus_store is None:
            return None
        blocks = _file_row_blocks(text)
        if not blocks:
            return None
        file_last = hashlib.sha256(blocks[-1].encode("utf-8")).hexdigest()
        table_last = self._bus_store.row_id_at(fence_seq)
        if table_last != file_last:
            return (
                f"the file's last row ({file_last[:12]}) is not the table's row at fence_seq "
                f"{fence_seq} ({(table_last or 'none')[:12]}); export the file up to fence_seq first"
            )
        return None

    def rollback_to_file(
        self,
        drain_timeout_s: float,
        *,
        restore: Callable[[], int] | None = None,
    ) -> ModelRollbackResult:
        """Restart the file judge on the file as it stands.

        ``restore`` runs while the fence holds and every append has drained: it writes the rows the file
        lacks, makes it writable and drops the export watermark, and returns how many rows it wrote. When
        it raises, the serve stays on the bus. With none, the rows the bus took after the flip stay on the
        bus alone. A file that is gone stays gone (the rollback is refused) rather than be recreated."""
        store = self._require_bus_store()
        prior, _ = self._fence.begin_handover()
        if prior is EnumLedgerAppendMode.FILE:
            self._fence.settle(EnumLedgerAppendMode.FILE)
            return ModelRollbackResult(
                restored=True,
                mode=EnumLedgerAppendMode.FILE,
                reason="already on the file judge",
                bus_rows_not_in_file=_bus_row_count(store),
            )
        if not self._fence.wait_drained(drain_timeout_s):
            self._fence.settle(prior)
            return ModelRollbackResult(
                restored=False,
                mode=prior,
                reason=f"in-flight appends did not drain within {drain_timeout_s}s; the serve stays on the bus",
                bus_rows_not_in_file=_bus_row_count(store),
            )
        text = self._file_text_or_none()
        if text is None:
            self._fence.settle(prior)
            return ModelRollbackResult(
                restored=False,
                mode=prior,
                reason="the ledger file is absent: a rollback restarts the file judge on the file as it stands and never recreates it as an export",
                bus_rows_not_in_file=_bus_row_count(store),
            )
        if restore is not None:
            try:
                written = restore()
            except Exception as exc:
                self._fence.settle(prior)
                return ModelRollbackResult(
                    restored=False,
                    mode=prior,
                    reason=(
                        "the file could not be brought up to the database's head, so the serve stays on "
                        f"the bus ({type(exc).__name__}: {exc})"
                    ),
                    bus_rows_not_in_file=_bus_row_count(store),
                )
            self._fence.settle(EnumLedgerAppendMode.FILE)
            return ModelRollbackResult(
                restored=True,
                mode=EnumLedgerAppendMode.FILE,
                reason=f"the file holds every row of the database ({written} written by the rollback); the file judge is back",
                bus_rows_not_in_file=0,
            )
        unchanged = (
            None
            if self._flip_file_sha256 is None
            else hashlib.sha256(text.encode("utf-8")).hexdigest()
            == self._flip_file_sha256
        )
        self._fence.settle(EnumLedgerAppendMode.FILE)
        return ModelRollbackResult(
            restored=True,
            mode=EnumLedgerAppendMode.FILE,
            reason="the file judge is back on the file as it stands; the bus rows were not exported",
            bus_rows_not_in_file=_bus_row_count(store),
            file_unchanged_since_flip=unchanged,
        )

    def _file_text_or_none(self) -> str | None:
        try:
            return self._require_reader().read_text()
        except FileNotFoundError:
            return None

    def _record_acceptance(
        self, request: ModelWorkLedgerAppendRequest, stamped_rows: str, cell: str
    ) -> None:
        """Write one acceptance per accepted row the judge gave a sequence (OMN-23152)."""
        if self._acceptance_recorder is None or self._sequence_source is None:
            return
        for block in _request_blocks(stamped_rows, cell):
            row_id = work_ledger_row_id("\n".join(block).strip())
            seq = self._sequence_source.sequence_of(row_id)
            if seq is not None:
                self._acceptance_recorder.record(
                    ModelWorkLedgerJudgeAcceptance(
                        row_id=row_id, ledger_seq=seq, request_id=request.request_id
                    )
                )


def _file_row_blocks(text: str) -> list[str]:
    blocks: list[list[str]] = []
    for line in text.splitlines():
        if _ROW_START.match(line):
            blocks.append([line])
        elif blocks and line.strip():
            blocks[-1].append(line)
    return ["\n".join(b).strip() for b in blocks]


def _bus_row_count(store: ProtocolBusLedgerStore) -> int:
    """The rows the store took; 0 when it does not answer (the result's reason says why it was asked)."""
    try:
        return _row_count(store.text())
    except LedgerStoreUnavailableError:
        return 0


def _row_count(text: str) -> int:
    return sum(1 for line in text.splitlines() if _ROW_START.match(line))


def terminal_refused(
    request: ModelWorkLedgerAppendRequest,
    receipt: ModelWorkLedgerAppendReceipt,
    refused_at: datetime,
) -> ModelWorkLedgerTerminalRefused | None:
    """The TERMINAL_REFUSED event for a refused request that carries TERMINAL rows.

    A refused TERMINAL leaves the CLAIM it closes open on the ledger; the event
    names the lanes, tickets and PRs of those rows so the refusal is loud.
    """
    if receipt.status is not EnumWorkLedgerAppendStatus.REFUSED:
        return None
    terminals = 0
    lanes: list[str] = []
    tickets: list[str] = []
    prs: list[str] = []
    for line in request.rows.splitlines():
        match = _ROW_START.match(line)
        if match is None or match[1].strip() != "TERMINAL":
            continue
        terminals += 1
        for field in (field.strip() for field in line.split("|")[2:]):
            name, _, value = field.partition("=")
            if not value:
                continue
            if name == "lane":
                lanes.append(value)
            elif name == "ticket":
                tickets.append(value)
            elif name == "pr":
                prs.extend(pr.strip() for pr in value.split(",") if pr.strip())
    if not terminals:
        return None
    return ModelWorkLedgerTerminalRefused(
        request_id=request.request_id,
        requested_by_lane=request.requested_by_lane,
        requesting_host=request.requesting_host,
        ledger_host=receipt.ledger_host,
        principal=receipt.principal,
        exit_code=receipt.exit_code,
        reason=receipt.message,
        terminal_lanes=tuple(dict.fromkeys(lanes)),
        tickets=tuple(dict.fromkeys(tickets)),
        prs=tuple(dict.fromkeys(prs)),
        refused_at=refused_at,
    )


def _request_lines(text: str, cell: str) -> list[int]:
    """Match the whole pipe cell, including a last cell without a trailing pipe."""
    pattern = re.compile(r" \| " + re.escape(cell) + r"(?= \||$)")
    return [
        index
        for index, line in enumerate(text.splitlines(), start=1)
        if _ROW_START.match(line) and pattern.search(line)
    ]


def blocks_digest(blocks: list[list[str]]) -> str:
    """The sha256 of a request's rows as one text, so a clash names what each side holds."""
    text = "\n".join(line for block in blocks for line in block)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _one_cell(text: str) -> str:
    """``text`` as one cell of one row: no line break and no separator in it."""
    return " ".join(text.splitlines()).replace("|", "/")


def refusal_row(claim: grammar.Row, digest: str, cell: str, refusal: str) -> str:
    """The one row that keeps the refusal of ``claim``; ``digest`` names the rows that were refused."""
    named = (
        ("principal", claim.value("principal")),
        ("ticket", claim.value("ticket")),
        ("target_lane", claim.value("lane")),
        ("attempted_run", claim.value("run")),
        ("refused_request", digest),
    )
    return " | ".join(
        (
            claim.stamp,
            "STATUS",
            f"lane={REFUSALS_LANE}",
            *(f"{key}={value}" for key, value in named if value),
            cell,
            f"REFUSED {_one_cell(refusal)}",
        )
    )


def _kept_refusal(rows: str, digest: str) -> str | None:
    """What a kept refusal told the sender, when ``rows`` keeps the one of a request with this digest."""
    row = grammar.parse_row(rows.strip())
    if (
        row is None
        or (row.row_type, row.value("lane")) != ("STATUS", REFUSALS_LANE)
        or row.value("refused_request") != digest
    ):
        return None
    return row.cells[-1].strip().removeprefix("REFUSED ")


def _request_blocks(text: str, cell: str) -> list[list[str]]:
    """Compare content and attribution on redelivery, including continuations."""
    blocks: list[list[str]] = []
    selected = False
    for line in text.splitlines():
        if _ROW_START.match(line):
            selected = bool(_request_lines(line, cell))
            if selected:
                blocks.append([line])
        elif selected:
            blocks[-1].append(line)
    for block in blocks:
        while block and not block[-1]:
            block.pop()
    return blocks
