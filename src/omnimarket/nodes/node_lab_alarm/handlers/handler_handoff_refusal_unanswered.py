# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The handoff-refusal-unanswered condition: a refusal notice nobody answered (OMN-23242).

The landing controller tells a hand-off lane's parent once that it keeps a pull request out, by a ledger MSG carrying
``gate=``, ``pr=`` and ``head=``. A notice is answered by an ACK whose ``re=`` names its ``id=``, or by a CLAIM stamped
after it whose ``pr=`` names the pull request. A pull request with a notice unanswered past the bound alarms while it is
open. It clears when every overdue notice is answered or the pull request leaves its repository's open list. Rows or an
open list that cannot be read are INDETERMINATE: they neither alarm nor clear what they could not judge.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_handoff_refusal_unanswered import (
    EnumHandoffRefusalOutcome,
    ModelHandoffRefusalCommand,
    ModelHandoffRefusalResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import (
    ModelHandoffRefusalUnansweredSettings,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    HandoffRowsUnreadableError,
    OpenPrsUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolHandoffRowReader,
    ProtocolOpenPrReader,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "handoff_refusal_unanswered"


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


@dataclass(frozen=True)
class _Notice:
    pr: str
    notice_id: str
    head: str
    gate: str
    parent: str
    at: datetime


def _row(line: str) -> tuple[datetime, str, dict[str, str]] | None:
    """Stamp, row type and ``key=value`` cells of one ledger row's first line."""
    parts = line.split("\n", 1)[0].split(" | ")
    if len(parts) < 3:
        return None
    try:
        stamp = datetime.fromisoformat(parts[0].strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    cells: dict[str, str] = {}
    for part in parts[2:]:
        key, separator, value = part.strip().partition("=")
        if (separator and key.isidentifier()) or key == "handoff-lane":
            cells.setdefault(key, value.strip())
    return (
        stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC),
        parts[1].strip(),
        cells,
    )


def _short_prs(cell: str) -> tuple[str, ...]:
    """``repo#n`` of every pull request a ``pr=`` cell names."""
    words = (w.strip().strip("`").rpartition("/")[2] for w in cell.split(","))
    return tuple(w.split()[0] for w in words if "#" in w)


def _read_rows(
    lines: tuple[str, ...], controller_lane: str
) -> tuple[list[_Notice], set[str], dict[str, datetime]]:
    """The controller's notices, the notice ids an ACK answered and each pull request's newest CLAIM."""
    notices: list[_Notice] = []
    acked: set[str] = set()
    claimed: dict[str, datetime] = {}
    for line in lines:
        parsed = _row(line)
        if parsed is None:
            continue
        stamp, row_type, cells = parsed
        if row_type == "ACK" and cells.get("re"):
            acked.add(cells["re"])
        elif row_type == "CLAIM":
            for pr in _short_prs(cells.get("pr", "")):
                claimed[pr] = max(stamp, claimed.get(pr, stamp))
        elif row_type == "MSG" and cells.get("from") == controller_lane:
            head, gate = cells.get("head", ""), cells.get("gate", "")
            for pr in _short_prs(cells.get("pr", ""))[:1]:
                if head and gate:
                    notices.append(
                        _Notice(
                            pr=pr,
                            notice_id=cells.get("id", ""),
                            head=head,
                            gate=gate,
                            parent=cells.get("to", ""),
                            at=stamp,
                        )
                    )
    return notices, acked, claimed


class HandlerHandoffRefusalUnanswered:
    """Alarm each open pull request whose oldest unanswered refusal notice is past the bound."""

    def __init__(
        self,
        *,
        settings: ModelHandoffRefusalUnansweredSettings,
        rows: ProtocolHandoffRowReader,
        prs: ProtocolOpenPrReader,
        clock: Callable[[], datetime],
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._rows = rows
        self._prs = prs
        self._clock = clock
        self._delivery = delivery

    def handle(self, request: ModelHandoffRefusalCommand) -> ModelHandoffRefusalResult:
        settings = self._settings
        now = self._clock()
        try:
            lines = self._rows.read(now - timedelta(seconds=settings.lookback_seconds))
        except HandoffRowsUnreadableError as exc:
            return self._finish(
                request,
                EnumHandoffRefusalOutcome.INDETERMINATE,
                (),
                (),
                ("unreadable:ledger-rows",),
                f"the ledger rows could not be read: {exc}",
            )
        notices, acked, claimed = _read_rows(lines, settings.controller_lane)
        overdue: dict[str, list[_Notice]] = {}
        for notice in notices:
            answered = notice.notice_id in acked or (
                notice.pr in claimed and claimed[notice.pr] > notice.at
            )
            age = (now - notice.at).total_seconds()
            if not answered and age > settings.unanswered_after_seconds:
                overdue.setdefault(notice.pr, []).append(notice)
        cleared = sorted({n.pr for n in notices} - set(overdue))
        open_by_repo: dict[str, frozenset[int] | None] = {}
        unread: list[str] = []
        alarms: list[str] = []
        for pr, pending in sorted(overdue.items()):
            repo, _, number = pr.partition("#")
            if repo not in open_by_repo:
                try:
                    open_by_repo[repo] = self._prs.open_numbers(
                        f"{settings.organization}/{repo}"
                    )
                except OpenPrsUnreadableError as exc:
                    open_by_repo[repo] = None
                    unread.append(f"{repo} ({exc})")
            numbers = open_by_repo[repo]
            if numbers is None:
                continue
            if not number.isdigit() or int(number) not in numbers:
                cleared.append(pr)
                continue
            oldest = min(pending, key=lambda n: n.at)
            newest = max(pending, key=lambda n: n.at)
            alarms.append(
                f"{pr}: refusal notice {oldest.notice_id} to {oldest.parent} unanswered for "
                f"{(now - oldest.at).total_seconds() / 3600:.1f}h (bound "
                f"{settings.unanswered_after_seconds / 3600:g}h): held at gate {newest.gate}, "
                f"head {newest.head[:12]}; {len(pending)} unanswered notice(s)"
            )
        evidence = (
            f"ledger rows read: {len(lines)}; refusal notices: {len(notices)}; "
            f"pull requests overdue: {len(overdue)}"
        )
        if unread:
            evidence += f"; UNREADABLE: {'; '.join(unread)}"
        outcome = (
            EnumHandoffRefusalOutcome.ALARM
            if alarms
            else EnumHandoffRefusalOutcome.INDETERMINATE
            if unread
            else EnumHandoffRefusalOutcome.OK
        )
        return self._finish(
            request,
            outcome,
            tuple(alarms),
            tuple(sorted(cleared)),
            tuple(f"unreadable:{line.partition(' (')[0]}" for line in unread),
            evidence,
        )

    def _finish(
        self,
        request: ModelHandoffRefusalCommand,
        outcome: EnumHandoffRefusalOutcome,
        alarms: tuple[str, ...],
        cleared: tuple[str, ...],
        reasons: tuple[str, ...],
        evidence: str,
    ) -> ModelHandoffRefusalResult:
        failure = ""
        if outcome is EnumHandoffRefusalOutcome.ALARM:
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif outcome is EnumHandoffRefusalOutcome.INDETERMINATE:
            failure = "indeterminate:" + ";".join(reasons)
        result = ModelHandoffRefusalResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=alarms,
            cleared_subjects=cleared,
            reasons=reasons,
            evidence=evidence,
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self, request: ModelHandoffRefusalCommand, result: ModelHandoffRefusalResult
    ) -> ModelHandoffRefusalResult:
        """Hand the verdict to the alarm delivery; a probe never delivers."""
        if self._delivery is None or not request.write:
            return result
        try:
            typed = []
            for line in result.alarms:
                subject, _, detail = line.partition(": ")
                typed.append(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
                )
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
                    cleared_subjects=result.cleared_subjects,
                    evidence=result.evidence,
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            for d in reply.deliveries
        ) + tuple(f"cleared {key}" for key in reply.cleared)
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelHandoffRefusalResult, entries: tuple[str, ...], failure: str
    ) -> ModelHandoffRefusalResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelHandoffRefusalResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "handoff_refusal_unanswered_run_completed"
        if result.outcome is EnumHandoffRefusalOutcome.OK
        else "handoff_refusal_unanswered_run_failed"
    ]
    return [
        (topics["handoff_refusal_unanswered_run_started"], {"correlation_id": cid}),
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        ),
    ]


__all__ = [
    "CONDITION",
    "HandlerHandoffRefusalUnanswered",
    "events_for",
    "load_topics",
]
