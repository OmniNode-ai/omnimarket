# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Classify every lane receipt by its result and hold the class to the one-hour rule (OMN-22967).

Rebuild plan 3.6 row 13 and W17: 13,826 of 20,112 clear results were failures while the TERMINAL
rows said handed-off. The sweep reads each lane TERMINAL and takes the worse of the claimed
``outcome`` and the lane's own result (``lane_result`` / ``result``, ``blocker``, ``engine_rc``),
so a hand-off that stopped on a blocker reads blocked and never done. Each receipt then gets a
class row. A class that is not a clean finish gets an action row when the error rule table has a
rule for its normalized class key. Inside one hour of its class row, such a receipt needs an
action row or a valid park (a citation and an unexpired ``review_by``). Past the hour with neither,
or with a park past its ``review_by``, the reading is NOT WORKING.

It writes class rows, action rows and one reading row, never a gate, a stop or an admission.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from omnimarket.models.error_normalizer import (
    ModelErrorClassNormalizeRequest,
    ModelErrorEvent,
)
from omnimarket.models.model_lane_result_sweep import (
    EnumLaneResultClass,
    EnumSweepState,
    ModelLaneReceipt,
    ModelLaneResultSweepCommand,
    ModelLaneResultSweepResult,
    ModelLaneRunReceipt,
    ModelReceiptVerdict,
)
from omnimarket.models.model_reading import (
    EnumReadingOutcome,
    EnumReadingVerdict,
    ModelLedgerEvidenceRow,
)
from omnimarket.nodes.node_error_class_normalize_compute.handlers.handler_error_class_normalize import (
    HandlerErrorClassNormalize,
)
from omnimarket.nodes.node_lane_result_sweep_effect.overlay import (
    ModelLaneResultSweepOverlay,
)
from omnimarket.nodes.node_lane_result_sweep_effect.receipts import (
    ProtocolLaneRunReceipts,
)
from omnimarket.nodes.node_lane_result_sweep_effect.silence_close import (
    close_silent_claims,
)
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    stamp_text,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    read_queries,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

ACTION_CLASS = "lane-result-class"
ACTION_ACTION = "lane-result-action"
ACTION_PARK = "lane-result-park"
ACTION_TRIAGE = "lane-result-triage"
ACTION_READING = "lane-result-reading"
_ROW_TYPE = "STATUS"
_SRC = "src=lane-result-sweep"
_EMPTY = {"", "none", "-", "n/a", "null"}
_TEXT_LIMIT = 500
_TRIAGE_BLOCKER_LIMIT = 160
_LANDING_CONTROLLER = "landing-controller"
#: TERMINAL outcomes that finish a ticket for the lane that failed it.
_FINISHING_OUTCOMES = frozenset({"done", "handed-off", "superseded"})
#: The runner's own closing line, written for every lane and naming only a host or a lease:
#: it says nothing about why the lane stopped, so it never gives an error class.
_RUNNER_CLOSING = re.compile(
    r"^(?:worker on host \S+ ended|remote lane on \S+ ended|cause lease released)\b"
)
_TRIAGE_STATES = frozenset(
    {EnumSweepState.NO_ACTION_AT_ONE_HOUR, EnumSweepState.PARK_EXPIRED}
)
#: The closing TERMINAL's ``closed-by`` cell (OMN-27494).
CLOSED_BY = "lane-result-sweep"
#: A delegation reason from the ledger's closed list: the sweep attempted no delegation, and the
#: receipt it closes from records none, so this is the one reason that is true of every close.
CLOSE_DELEGATION_REASON = "not-attempted:swept-from-receipt"
#: Receipt statuses that mean the engine ended, and the outcome each gives the closing TERMINAL.
_FINISHED_STATUS_OUTCOME = {"done": "done", "failed": "failed", "lane-error": "failed"}
ACT_SUCCESSOR_CLAIM = "successor-claim"
ACT_HANDED_OFF = "handed-off"
ACT_TICKET_DONE = "ticket-done"


def _cell(row: ModelLedgerEvidenceRow, name: str) -> str:
    value = row.cells.get(name, "").strip()
    return "" if value.lower() in _EMPTY else value


def _clean(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def _closing_text(row: ModelLedgerEvidenceRow) -> str:
    last = row.raw.rsplit(" | ", 1)[-1]
    if "=" in last.split(" ", 1)[0] or _RUNNER_CLOSING.match(last.strip()):
        return ""
    return last[:_TEXT_LIMIT]


def _row_pr(row: ModelLedgerEvidenceRow) -> str:
    return _cell(row, "pr") or _cell(row, "handed-off")


def receipt_of(row: ModelLedgerEvidenceRow) -> ModelLaneReceipt | None:
    """One TERMINAL row as a receipt, or None when it names no lane or outcome."""
    lane = _cell(row, "lane")
    outcome = _cell(row, "outcome")
    if not lane or not outcome:
        return None
    rc = _cell(row, "engine_rc")
    blocker = _clean(_cell(row, "blocker"))
    return ModelLaneReceipt(
        lane=lane,
        ticket=_cell(row, "ticket"),
        finished_at=row.stamp,
        terminal_outcome=outcome,
        result_outcome=_cell(row, "lane_result") or _cell(row, "result"),
        blocker=blocker,
        engine_rc=int(rc) if rc.lstrip("-").isdigit() else None,
        pr=_row_pr(row),
        error_text=blocker
        or _clean(_cell(row, "reason"))
        or _clean(_closing_text(row))
        or (
            f"result {result}"
            if (result := (_cell(row, "lane_result") or _cell(row, "result")))
            else ""
        ),
    )


def classify(
    receipt: ModelLaneReceipt,
    outcome_classes: Mapping[str, EnumLaneResultClass],
    result_classes: Mapping[str, EnumLaneResultClass],
) -> EnumLaneResultClass:
    """The worst class any signal of the receipt gives (AC1).

    The claimed ``outcome`` and the lane's own ``result`` are each read through the overlay's
    vocabulary (an unlisted token is unknown, so a new word shows instead of passing as done). A
    blocker reads blocked and a non-zero engine exit reads failed whatever was claimed, so a
    ``handed-off`` TERMINAL that stopped on a blocker is blocked and never done.
    """
    signals = [
        outcome_classes.get(
            receipt.terminal_outcome.lower(), EnumLaneResultClass.UNKNOWN
        )
    ]
    if receipt.result_outcome:
        signals.append(
            result_classes.get(
                receipt.result_outcome.lower(), EnumLaneResultClass.UNKNOWN
            )
        )
    if receipt.blocker:
        signals.append(EnumLaneResultClass.BLOCKED)
    if receipt.engine_rc not in (None, 0):
        signals.append(EnumLaneResultClass.FAILED)
    return max(signals, key=lambda member: member.severity)


@dataclass(frozen=True)
class _Evidence:
    """One row of the ledger that shows a receipt was acted on."""

    act: str
    lane: str
    stamp: datetime

    @property
    def cite(self) -> str:
        return f"{self.lane}@{self.stamp.strftime('%Y-%m-%dT%H:%M:%SZ')}"


class _LedgerActions:
    """The CLAIM, MSG and TERMINAL rows a receipt is judged against (OMN-22965).

    A receipt is acted on when, after it finished, the ledger holds a CLAIM by another lane
    (successor-claim), a MSG to the landing controller (handed-off), or a TERMINAL that finished it
    (ticket-done). The first row in that order, earliest within a kind, is the evidence.

    The evidence is keyed by pull request when the receipt has one: the TERMINAL's ``pr`` or
    ``handed-off`` cell, else the ``pr`` cell of its own lane's CLAIM on the ticket. An umbrella
    ticket is shared by many pull requests, so a row of another pull request never counts. A
    receipt with no pull request is keyed by its ticket, unless more than one pull request shares
    that ticket, when it has no evidence at all.
    """

    def __init__(
        self,
        claims: tuple[ModelLedgerEvidenceRow, ...],
        messages: tuple[ModelLedgerEvidenceRow, ...],
        terminals: tuple[ModelLedgerEvidenceRow, ...],
    ) -> None:
        self._claims = sorted(claims, key=lambda r: r.stamp)
        self._messages = sorted(
            (m for m in messages if _cell(m, "to") == _LANDING_CONTROLLER),
            key=lambda r: r.stamp,
        )
        self._terminals = sorted(
            (
                t
                for t in terminals
                if _cell(t, "outcome").lower() in _FINISHING_OUTCOMES
            ),
            key=lambda r: r.stamp,
        )
        shared: dict[str, set[str]] = {}
        for row in (*claims, *terminals):
            pr = _row_pr(row)
            if pr and _cell(row, "ticket"):
                shared.setdefault(_cell(row, "ticket"), set()).add(pr)
        self._shared = frozenset(t for t, prs in shared.items() if len(prs) > 1)

    def _pr_of(self, receipt: ModelLaneReceipt) -> str:
        """The receipt's pull request: its own cell, else the CLAIM of its lane on the ticket."""
        if receipt.pr:
            return receipt.pr
        for row in reversed(self._claims):
            if (
                row.stamp <= receipt.finished_at
                and _cell(row, "lane") == receipt.lane
                and _cell(row, "ticket") == receipt.ticket
                and _cell(row, "pr")
            ):
                return _cell(row, "pr")
        return ""

    def find(self, receipt: ModelLaneReceipt) -> _Evidence | None:
        pr = self._pr_of(receipt)
        ticket = receipt.ticket
        if not pr and (not ticket or ticket in self._shared):
            return None

        def names(row: ModelLedgerEvidenceRow, pr_cell: str) -> bool:
            if pr:
                return pr_cell == pr
            return _cell(row, "ticket") == ticket

        for row in self._claims:
            if (
                row.stamp > receipt.finished_at
                and names(row, _cell(row, "pr"))
                and _cell(row, "lane") not in ("", receipt.lane)
            ):
                return _Evidence(ACT_SUCCESSOR_CLAIM, _cell(row, "lane"), row.stamp)
        for row in self._messages:
            if row.stamp > receipt.finished_at and names(row, _cell(row, "pr")):
                return _Evidence(
                    ACT_HANDED_OFF,
                    _cell(row, "from") or _cell(row, "lane"),
                    row.stamp,
                )
        for row in self._terminals:
            if (
                row.stamp > receipt.finished_at
                and names(row, _row_pr(row))
                and _cell(row, "lane") != receipt.lane
            ):
                return _Evidence(ACT_TICKET_DONE, _cell(row, "lane"), row.stamp)
        return None


@dataclass
class _Existing:
    """What the sweep's own rows already say about one receipt."""

    class_at: datetime | None = None
    acted: bool = False
    triaged: bool = False
    parks: list[tuple[str, datetime]] = field(default_factory=list)


def _parse_time(text: str) -> datetime | None:
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return None


def fold_existing(
    rows: tuple[ModelLedgerEvidenceRow, ...], writer_lane: str
) -> dict[str, _Existing]:
    """Fold the sweep's own rows by receipt. A park counts only with a citation and a review time.

    Only a row written under the sweep's own lane is evidence: another writer's row naming the
    same receipt and action is not.
    """
    folded: dict[str, _Existing] = {}
    for row in rows:
        if row.lane != writer_lane:
            continue
        key = _cell(row, "receipt")
        action = _cell(row, "action")
        if not key or not action.startswith("lane-result-"):
            continue
        state = folded.setdefault(key, _Existing())
        if action == ACTION_CLASS:
            if state.class_at is None or row.stamp < state.class_at:
                state.class_at = row.stamp
        elif action == ACTION_ACTION:
            state.acted = True
        elif action == ACTION_TRIAGE:
            state.triaged = True
        elif action == ACTION_PARK:
            cite = _cell(row, "cite")
            review_by = _parse_time(_cell(row, "review_by"))
            if cite and review_by is not None:
                state.parks.append((cite, review_by))
    return folded


class HandlerLaneResultSweep:
    """``handle(ModelLaneResultSweepCommand) -> ModelLaneResultSweepResult``."""

    def __init__(
        self,
        *,
        overlay: ModelLaneResultSweepOverlay,
        ledger: ProtocolLedgerRowSource,
        appender: ProtocolReadingAppender | None,
        clock: Callable[[], datetime],
        run_receipts: ProtocolLaneRunReceipts,
    ) -> None:
        self._run_receipts = run_receipts
        self._overlay = overlay
        self._ledger = ledger
        self._appender = appender
        self._clock = clock
        self._normalizer = HandlerErrorClassNormalize()
        #: The verdicts of the last pass that could read, named again when a pass cannot.
        self._last_verdicts: tuple[ModelReceiptVerdict, ...] = ()

    # ---- reading -------------------------------------------------------------------------

    def handle(
        self, command: ModelLaneResultSweepCommand
    ) -> ModelLaneResultSweepResult:
        if command.write and self._appender is None:
            return self._failed(command, "no-appender-for-a-writing-run")
        now = self._clock().astimezone(UTC)
        until = now + timedelta(seconds=1)
        terminals, sweep_rows, claim_rows, message_rows = read_queries(
            self._ledger,
            (
                ModelLedgerQuery(since=command.since, until=until, row_type="TERMINAL"),
                ModelLedgerQuery(
                    since=command.since,
                    until=until,
                    row_type=_ROW_TYPE,
                    term="action=lane-result-",
                ),
                ModelLedgerQuery(since=command.since, until=until, row_type="CLAIM"),
                ModelLedgerQuery(since=command.since, until=until, row_type="MSG"),
            ),
        )
        # One failed pass fails every query with the same cause: name it once.
        errors = list(
            dict.fromkeys(
                r.error
                for r in (terminals, sweep_rows, claim_rows, message_rows)
                if r.error
            )
        )
        if errors:
            return self._unreadable(command, now, errors)

        actions = _LedgerActions(claim_rows.rows, message_rows.rows, terminals.rows)
        existing = fold_existing(sweep_rows.rows, self._overlay.publish.lane)
        receipts = [
            receipt
            for row in terminals.rows
            if (receipt := receipt_of(row)) is not None
        ]
        deadline = timedelta(seconds=self._overlay.publish.action_deadline_seconds)
        verdicts: list[ModelReceiptVerdict] = []
        written: list[str] = []
        ordered = sorted(receipts, key=lambda r: (r.finished_at, r.lane))
        open_triage = sum(
            1
            for receipt in ordered
            if (state := existing.get(receipt.receipt_key)) is not None
            and state.triaged
            and not state.acted
        )
        triage_over = 0
        for receipt in ordered:
            verdict = self._judge(
                receipt,
                existing.get(receipt.receipt_key),
                now,
                deadline,
                actions.find(receipt),
            )
            if command.write:
                try:
                    verdict = self._write_rows(receipt, verdict, existing, now, written)
                    if verdict.state in _TRIAGE_STATES:
                        triage = existing[receipt.receipt_key]
                        if not triage.triaged and (
                            open_triage
                            >= self._overlay.normalizer_facts.configuration.max_open_triage
                        ):
                            triage_over += 1
                        elif not triage.triaged:
                            self._append_triage(receipt, verdict, now, written)
                            triage.triaged = True
                            open_triage += 1
                        verdict = verdict.model_copy(update={"triaged": triage.triaged})
                except RuntimeError as exc:
                    # An append that did not land stops the run; the rows already
                    # appended stay named, and the reading is not written over a gap.
                    return ModelLaneResultSweepResult(
                        correlation_id=command.correlation_id,
                        status="failed",
                        rows_written=tuple(written),
                        failure=str(exc),
                    )
            verdicts.append(verdict)

        would_close, closed = self._close_finished(
            command, claim_rows.rows, terminals.rows, now
        )
        if isinstance(closed, str):
            return ModelLaneResultSweepResult(
                correlation_id=command.correlation_id,
                status="failed",
                rows_written=tuple(written),
                failure=closed,
            )
        silence = close_silent_claims(
            self._overlay, self._ledger, self._appender, now, write=command.write
        )
        if silence.error:
            return ModelLaneResultSweepResult(
                correlation_id=command.correlation_id,
                status="failed",
                rows_written=(
                    *written,
                    *(r for _, r in closed),
                    *(r for _, r in silence.closed),
                ),
                failure=silence.error,
            )
        reasons = tuple(f"{v.state.value}:{v.lane}" for v in verdicts if v.state.fails)
        self._last_verdicts = tuple(verdicts)
        result = ModelLaneResultSweepResult(
            correlation_id=command.correlation_id,
            status="completed",
            verdict=EnumReadingVerdict.NOT_WORKING
            if reasons
            else EnumReadingVerdict.WORKING,
            outcome=EnumReadingOutcome.READ,
            reasons=reasons,
            verdicts=tuple(verdicts),
            rows_written=tuple(written),
            triage_over=triage_over,
            would_close=would_close,
            closed=tuple(c for c, _ in closed),
            silence_closed=tuple(c for c, _ in silence.closed),
            silence_remaining=silence.remaining,
        )
        if closed or silence.closed:
            result = result.model_copy(
                update={
                    "rows_written": (
                        *result.rows_written,
                        *(r for _, r in closed),
                        *(r for _, r in silence.closed),
                    )
                }
            )
        return self._write_reading(command, result, now) if command.write else result

    def _close_finished(
        self,
        command: ModelLaneResultSweepCommand,
        claims: tuple[ModelLedgerEvidenceRow, ...],
        terminals: tuple[ModelLedgerEvidenceRow, ...],
        now: datetime,
    ) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...] | str]:
        """Close each finished lane that holds an open CLAIM and has no TERMINAL (OMN-27494).

        A finished lane is one whose run receipt says ``done`` or ``failed`` and carries an exit code.
        Its CLAIM is open when the lane has written no TERMINAL after it. The row written names the
        CLAIM it closes, the outcome the receipt gives, ``closed-by=lane-result-sweep`` and a
        delegation reason from the ledger's closed list. A read-only run returns the lanes it would
        close and writes nothing. The second value is the ``(lane, row)`` pairs appended, or the
        failure text when an append did not land.
        """
        finished: dict[str, ModelLaneRunReceipt] = {
            r.lane: r
            for r in self._run_receipts.read()
            if r.status in _FINISHED_STATUS_OUTCOME and r.exit_code is not None
        }
        newest: dict[str, ModelLedgerEvidenceRow] = {}
        for row in sorted(claims, key=lambda r: r.stamp):
            lane = _cell(row, "lane")
            if lane in finished:
                newest[lane] = row
        would: list[str] = []
        closed: list[tuple[str, str]] = []
        for lane, claim_row in newest.items():
            receipt = finished[lane]
            ticket = _cell(claim_row, "ticket")
            if receipt.ticket and ticket and receipt.ticket != ticket:
                continue
            claim_at = stamp_text(claim_row.stamp)
            if any(
                _cell(t, "lane") == lane
                and (_cell(t, "closes-CLAIM") == claim_at or t.stamp >= claim_row.stamp)
                for t in terminals
            ):
                continue
            would.append(lane)
            if not command.write:
                continue
            outcome = _FINISHED_STATUS_OUTCOME[receipt.status]
            if outcome == "done" and receipt.exit_code != 0:
                outcome = "failed"
            worktree = _cell(claim_row, "worktree")
            cells = [
                f"lane={lane}",
                *([f"ticket={ticket}"] if ticket else []),
                f"actor={self._overlay.publish.actor}",
                "model=none",
                "friction=none",
                f"outcome={outcome}",
                f"closes-CLAIM={claim_at}",
                f"closed-by={CLOSED_BY}",
                f"worktree=kept:{worktree}:not-removed-by-sweep"
                if worktree
                else "worktree=none",
                f"delegated=0 delegation_reason={CLOSE_DELEGATION_REASON}",
                f"lane {lane} receipt status={receipt.status} exit_code={receipt.exit_code}; "
                "closed by the lane result sweep because the lane wrote no TERMINAL",
            ]
            try:
                text = self._append(
                    "terminal-close",
                    f"{lane}|{claim_at}",
                    now,
                    " | ".join(cells),
                    row_type="TERMINAL",
                )
            except RuntimeError as exc:
                return tuple(would), str(exc)
            closed.append((lane, text))
        return tuple(would), tuple(closed)

    def _classify(self, receipt: ModelLaneReceipt) -> EnumLaneResultClass:
        return classify(
            receipt, self._overlay.outcome_classes, self._overlay.result_classes
        )

    def _classify_text(self, receipt: ModelLaneReceipt) -> tuple[str, str, str]:
        """Class key, rule id and action kind for a receipt, from the error rule table."""
        text = receipt.error_text or f"lane result {self._classify(receipt).value}"
        try:
            key = self._normalizer.handle(
                ModelErrorClassNormalizeRequest(
                    event=ModelErrorEvent(
                        source=self._overlay.source,
                        producer=self._overlay.producer,
                        text=text,
                    ),
                    facts=self._overlay.normalizer_facts,
                )
            ).class_key
        except ValueError:
            return "", "", ""
        for rule in self._overlay.error_rule_document.get("error_rules", []):
            if key in rule.get("class_keys", []):
                action = rule.get("action") or {}
                kind = str(action.get("kind", "")).strip()
                if not kind:
                    # A rule that names no action is no action: it must not satisfy the policy.
                    continue
                return key, str(rule.get("id", "")), kind
        return key, "", ""

    def _judge(
        self,
        receipt: ModelLaneReceipt,
        existing: _Existing | None,
        now: datetime,
        deadline: timedelta,
        evidence: _Evidence | None = None,
    ) -> ModelReceiptVerdict:
        effective = self._classify(receipt)
        class_key, rule_id = "", ""
        if effective.needs_action:
            class_key, rule_id, _ = self._classify_text(receipt)
        reasons: list[str] = []
        if receipt.terminal_outcome.lower() != effective.value:
            reasons.append(f"claimed-{receipt.terminal_outcome.lower()}")
        unclassified = existing is None or existing.class_at is None
        join = self._overlay.join_j12
        # J12: every typed receipt, clean or not, has its class row inside the join window.
        join_late = (
            unclassified
            and join is not None
            and now - receipt.finished_at
            > timedelta(seconds=join.class_row_deadline_seconds)
        )
        if join_late:
            state = EnumSweepState.UNCLASSIFIED_LATE
        elif not effective.needs_action:
            state = EnumSweepState.CLEAR
        elif existing is None or existing.class_at is None:
            late = now - receipt.finished_at >= deadline
            if evidence is not None:
                state = EnumSweepState.ACTED
            elif late:
                state = EnumSweepState.UNCLASSIFIED_LATE
            else:
                state = EnumSweepState.PENDING
        elif existing.acted or evidence is not None:
            state = EnumSweepState.ACTED
        elif any(review_by > now for _, review_by in existing.parks):
            state = EnumSweepState.PARKED
        elif existing.parks:
            state = EnumSweepState.PARK_EXPIRED
        elif now - existing.class_at >= deadline:
            state = EnumSweepState.NO_ACTION_AT_ONE_HOUR
        else:
            state = EnumSweepState.PENDING
        return ModelReceiptVerdict(
            lane=receipt.lane,
            ticket=receipt.ticket,
            receipt_key=receipt.receipt_key,
            terminal_outcome=receipt.terminal_outcome,
            effective_class=effective,
            state=state,
            class_key=class_key,
            rule_id=rule_id,
            reasons=tuple(reasons),
            act=evidence.act if evidence is not None and effective.needs_action else "",
            cite=evidence.cite
            if evidence is not None and effective.needs_action
            else "",
            triaged=state in _TRIAGE_STATES
            and existing is not None
            and existing.triaged,
        )

    # ---- writing -------------------------------------------------------------------------

    def _cells(self, action: str, receipt: ModelLaneReceipt, *more: str) -> str:
        publish = self._overlay.publish
        cells = [
            f"lane={publish.lane}",
            _SRC,
            f"actor={publish.actor}",
            "model=none",
            f"piece={publish.piece}",
            f"action={action}",
            f"receipt={receipt.receipt_key}",
            f"receipt_lane={receipt.lane}",
            *([f"ticket={receipt.ticket}"] if receipt.ticket else []),
            *more,
        ]
        return " | ".join(cells)

    def _append(
        self,
        kind: str,
        receipt_key: str,
        now: datetime,
        cells: str,
        *,
        row_type: str = _ROW_TYPE,
    ) -> str:
        assert self._appender is not None
        row = f"{stamp_text(now)} | {row_type} | {cells}"
        request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{kind}|{receipt_key}"))
        outcome = self._appender.append(row + "\n", request_id)
        if not outcome.ok:
            raise RuntimeError(f"append-failed:{outcome.status}")
        return row

    def _write_rows(
        self,
        receipt: ModelLaneReceipt,
        verdict: ModelReceiptVerdict,
        existing: dict[str, _Existing],
        now: datetime,
        rows: list[str],
    ) -> ModelReceiptVerdict:
        """Write the class row, and the action row a matching rule gives; return the new state.

        Each row is added to ``rows`` the moment its append lands, so a later append that fails
        leaves the earlier row named. A class row that already stands does not stop a missing
        action row from being written.
        """
        state = existing.get(receipt.receipt_key)
        _, rule_id, action_kind = (
            self._classify_text(receipt)
            if verdict.effective_class.needs_action
            else ("", "", "")
        )
        # A real action the ledger shows needs no rule; it wins over a rule's planned one.
        if verdict.act:
            rule_id = ""
        if state is not None and state.class_at is not None:
            if state.acted or state.parks or not (rule_id or verdict.act):
                return verdict
            self._append_action(receipt, verdict, rule_id, action_kind, now, rows)
            state.acted = True
            return verdict.model_copy(update={"state": EnumSweepState.ACTED})
        rows.append(
            self._append(
                ACTION_CLASS,
                receipt.receipt_key,
                now,
                self._cells(
                    ACTION_CLASS,
                    receipt,
                    f"terminal={receipt.terminal_outcome}",
                    f"effective={verdict.effective_class.value}",
                    f"class_key={verdict.class_key or 'none'}",
                    f"rule={rule_id or 'none'}",
                    f"overlay_hash={self._overlay.overlay_hash()}",
                ),
            )
        )
        acted = bool(rule_id or verdict.act) and verdict.effective_class.needs_action
        if acted:
            self._append_action(receipt, verdict, rule_id, action_kind, now, rows)
        new_state = verdict.state
        if verdict.state is EnumSweepState.PENDING and acted:
            new_state = EnumSweepState.ACTED
        existing[receipt.receipt_key] = _Existing(class_at=now, acted=acted)
        return verdict.model_copy(update={"state": new_state})

    def _append_action(
        self,
        receipt: ModelLaneReceipt,
        verdict: ModelReceiptVerdict,
        rule_id: str,
        action_kind: str,
        now: datetime,
        rows: list[str],
    ) -> None:
        more: tuple[str, ...]
        if verdict.act:
            more = (
                "rule=none",
                f"act={verdict.act}",
                f"cite={verdict.cite}",
                "mode=live",
            )
        else:
            mode = next(
                (
                    str(r.get("mode", ""))
                    for r in self._overlay.error_rule_document.get("error_rules", [])
                    if r.get("id") == rule_id
                ),
                "",
            )
            more = (f"rule={rule_id}", f"act={action_kind}", f"mode={mode or 'none'}")
        rows.append(
            self._append(
                ACTION_ACTION,
                receipt.receipt_key,
                now,
                self._cells(ACTION_ACTION, receipt, *more),
            )
        )

    def _append_triage(
        self,
        receipt: ModelLaneReceipt,
        verdict: ModelReceiptVerdict,
        now: datetime,
        rows: list[str],
    ) -> None:
        """One row naming the lane, ticket, outcome and the start of the blocker (OMN-22965)."""
        blocker = (receipt.blocker or receipt.error_text)[:_TRIAGE_BLOCKER_LIMIT]
        rows.append(
            self._append(
                ACTION_TRIAGE,
                receipt.receipt_key,
                now,
                self._cells(
                    ACTION_TRIAGE,
                    receipt,
                    f"outcome={verdict.effective_class.value}",
                    f"class_key={verdict.class_key or 'none'}",
                    f"blocker={blocker or 'none'}",
                ),
            )
        )

    def _write_reading(
        self,
        command: ModelLaneResultSweepCommand,
        result: ModelLaneResultSweepResult,
        now: datetime,
    ) -> ModelLaneResultSweepResult:
        assert result.verdict is not None
        assert result.outcome is not None
        failing = [v for v in result.verdicts if v.state.fails]
        triaged = [v for v in result.verdicts if v.triaged]
        content = hashlib.sha256(
            "|".join([result.verdict.value, *result.reasons, stamp_text(now)]).encode(
                "utf-8"
            )
        ).hexdigest()[:24]
        publish = self._overlay.publish
        cells = " | ".join(
            [
                f"lane={publish.lane}",
                _SRC,
                f"actor={publish.actor}",
                "model=none",
                f"piece={publish.piece}",
                f"action={ACTION_READING}",
                f"verdict={result.verdict.value}",
                f"outcome={result.outcome.value}",
                f"reason={','.join(result.reasons) or 'none'}",
                f"receipts={len(result.verdicts)}",
                f"failing={len(failing)}",
                f"triage={len(triaged)}",
                f"triage_lanes={','.join(v.lane for v in triaged) or 'none'}",
                f"triage_over={result.triage_over}",
                f"deadline={publish.action_deadline_seconds}",
                f"content={content}",
                f"overlay_hash={self._overlay.overlay_hash()}",
            ]
        )
        try:
            row = self._append(ACTION_READING, content, now, cells)
        except RuntimeError as exc:
            return result.model_copy(update={"status": "failed", "failure": str(exc)})
        return result.model_copy(update={"rows_written": (*result.rows_written, row)})

    # ---- failures ------------------------------------------------------------------------

    def _failed(
        self, command: ModelLaneResultSweepCommand, why: str
    ) -> ModelLaneResultSweepResult:
        return ModelLaneResultSweepResult(
            correlation_id=command.correlation_id, status="failed", failure=why
        )

    def _unreadable(
        self,
        command: ModelLaneResultSweepCommand,
        now: datetime,
        errors: list[str],
    ) -> ModelLaneResultSweepResult:
        result = ModelLaneResultSweepResult(
            correlation_id=command.correlation_id,
            status="completed",
            verdict=EnumReadingVerdict.NOT_WORKING,
            outcome=EnumReadingOutcome.SOURCE_UNREADABLE,
            reasons=tuple(f"ledger-unreadable:{_clean(e or '')}" for e in errors),
            verdicts=self._last_verdicts,
        )
        return self._write_reading(command, result, now) if command.write else result


__all__ = [
    "ACTION_ACTION",
    "ACTION_CLASS",
    "ACTION_PARK",
    "ACTION_READING",
    "ACTION_TRIAGE",
    "HandlerLaneResultSweep",
    "classify",
    "fold_existing",
    "receipt_of",
]
