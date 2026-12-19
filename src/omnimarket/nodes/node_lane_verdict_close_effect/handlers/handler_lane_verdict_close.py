# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane's superseded-draft verdict closes the pull request under the controller's close rule (OMN-27913).

A lane that finds its draft superseded ends its TERMINAL ``outcome=superseded`` with a ``superseded-by=<repo>#<n>``
cell and a ``head=<sha>`` cell, and nothing acted on it. This handler reads each such TERMINAL for a lane whose
CLAIM names the pull request in ``pr=``, reads the pull request live, and applies the landing controller's rule
(``close_superseded_verdict``): the PR is open at the head the lane judged, and either its net diff is empty or
the superseder it names (never the PR itself) is merged. Only then does it take the PR claim, comment the verdict
and close. Each PR is judged once per head: a STATUS row ``src=lane-verdict-close`` with the pr and head is the
record, and a second pass over the same TERMINAL finds it and writes nothing. A read that fails writes no row, so
the next pass reads again; nothing is closed on a guess.

The rule is ported, not the controller: the same refusals in the same order, over one live read.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from omnimarket.models.model_reading import ModelLedgerEvidenceRow
from omnimarket.nodes.node_lane_verdict_close_effect.models import (
    ModelLaneVerdictCloseCommand,
    ModelLaneVerdictCloseResult,
    ModelPrLive,
    ModelVerdictRecord,
    ProtocolPrLiveRead,
    ProtocolPrWrites,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    read_queries,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

SRC = "src=lane-verdict-close"
_EMPTY = {"", "none", "-", "n/a", "null"}
_SHA = re.compile(r"^[0-9a-f]{40}$")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_TERMINAL_STATES = frozenset({"MERGED", "CLOSED"})


def _cell(row: ModelLedgerEvidenceRow, name: str) -> str:
    value = row.cells.get(name, "").strip()
    return "" if value.lower() in _EMPTY else value


def _short(ref: str) -> str:
    """``<repo>#<n>`` of ``<owner>/<repo>#<n>`` or ``<repo>#<n>``, lowercased for comparison."""
    return ref.rsplit("/", 1)[-1].lower()


def close_verdict(
    pr: str,
    judged_head: str,
    superseded_by: str,
    live: ModelPrLive | None,
    superseder: ModelPrLive | None,
) -> tuple[str, str]:
    """The controller's rule: ``close``, ``already_closed`` or ``refuse`` with the reason."""
    if live is None:
        return "refuse", "the PR could not be read live"
    state = live.state.upper()
    if state in _TERMINAL_STATES:
        return "already_closed", f"the PR is {state.lower()}"
    if not _SHA.match(judged_head):
        return "refuse", "the TERMINAL names no head"
    if judged_head != live.head:
        return "refuse", f"the head moved from {judged_head[:12]} to {live.head[:12]}"
    if live.additions == 0 and live.deletions == 0 and live.changed_files == 0:
        return "close", "its net diff against its base is empty"
    if not superseded_by:
        return "refuse", "its diff is not empty and the TERMINAL names no superseder"
    if _short(superseded_by) == _short(pr):
        return "refuse", "the superseder named is the PR itself"
    sup_state = superseder.state.upper() if superseder else "unreadable"
    if sup_state != "MERGED":
        word = "open" if sup_state == "OPEN" else sup_state.lower()
        return "refuse", f"the superseder {superseded_by} is {word}, not merged"
    return "close", f"superseded by the merged {superseded_by}"


class HandlerLaneVerdictClose:
    """Reads superseded TERMINALs, judges each PR once per head, closes or refuses, and records one STATUS row."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _service(self, protocol: object) -> Any:
        # The protocol is the container's lookup key; it is never instantiated.
        key = cast("type[Any]", protocol)
        found = self._container.get_service_optional(key)
        if found is None:
            raise ValueError(
                f"no {getattr(protocol, '__name__', protocol)} is registered in the container"
            )
        return found

    def handle(
        self, request: ModelLaneVerdictCloseCommand
    ) -> ModelLaneVerdictCloseResult:
        now = request.now
        until = now + timedelta(seconds=1)
        ledger = self._service(ProtocolLedgerRowSource)
        reads = read_queries(
            ledger,
            tuple(
                ModelLedgerQuery(since=request.since, until=until, row_type=kind)
                for kind in ("CLAIM", "TERMINAL", "STATUS")
            ),
        )
        errors = list(dict.fromkeys(r.error for r in reads if r.error))
        if errors:
            return ModelLaneVerdictCloseResult(
                correlation_id=request.correlation_id,
                status="failed",
                error="ledger-unreadable:" + ";".join(errors),
            )
        rows = sorted(
            (row for read in reads for row in read.rows), key=lambda r: r.stamp
        )
        judged = {
            (_cell(r, "pr"), _cell(r, "head"))
            for r in rows
            if r.row_type == "STATUS" and SRC in r.raw
        }
        records: list[ModelVerdictRecord] = []
        written: list[str] = []
        for term in (r for r in rows if r.row_type == "TERMINAL"):
            lane = _cell(term, "lane")
            superseded_by = _cell(term, "superseded-by")
            head = _cell(term, "head")
            if _cell(term, "outcome") != "superseded" or not (
                lane and superseded_by and head
            ):
                continue
            pr = self._claimed_pr(rows, lane, term.stamp)
            if not pr:
                continue
            if (pr, head) in judged:
                records.append(
                    ModelVerdictRecord(
                        lane=lane,
                        pr=pr,
                        head=head,
                        superseded_by=superseded_by,
                        verdict="already_judged",
                        reason="judged at this head already",
                    )
                )
                continue
            record = self._judge(request, lane, pr, head, superseded_by, written)
            if record.verdict != "unreadable":
                judged.add((pr, head))
            records.append(record)
        return ModelLaneVerdictCloseResult(
            correlation_id=request.correlation_id,
            status="completed",
            records=tuple(records),
            rows=tuple(written),
        )

    @staticmethod
    def _claimed_pr(
        rows: list[ModelLedgerEvidenceRow], lane: str, before: datetime
    ) -> str:
        """The ``pr=`` cell of the lane's newest CLAIM at or before its TERMINAL."""
        claims = [
            r
            for r in rows
            if r.row_type == "CLAIM" and _cell(r, "lane") == lane and r.stamp <= before
        ]
        return _cell(claims[-1], "pr") if claims else ""

    def _judge(
        self,
        request: ModelLaneVerdictCloseCommand,
        lane: str,
        pr: str,
        head: str,
        superseded_by: str,
        written: list[str],
    ) -> ModelVerdictRecord:
        prs = self._service(ProtocolPrLiveRead)
        live = prs.read(pr)
        if live is None:
            return ModelVerdictRecord(
                lane=lane,
                pr=pr,
                head=head,
                superseded_by=superseded_by,
                verdict="unreadable",
                reason="the PR could not be read live",
            )
        superseder = None
        if _short(superseded_by) != _short(pr):
            superseder = prs.read(superseded_by)
        verdict, reason = close_verdict(pr, head, superseded_by, live, superseder)
        if verdict == "refuse" and reason.endswith("unreadable, not merged"):
            return ModelVerdictRecord(
                lane=lane,
                pr=pr,
                head=head,
                superseded_by=superseded_by,
                verdict="unreadable",
                reason=reason,
            )
        outcome = verdict
        if verdict == "close" and request.write:
            writes = self._service(ProtocolPrWrites)
            writes.claim(pr)
            writes.comment(
                pr,
                f"Lane {lane} judged this pull request superseded at head {head}. "
                f"Verdict: close. Reason: {reason}.",
            )
            try:
                writes.close(pr)
            except Exception as exc:
                outcome, reason = (
                    "refuse",
                    f"close failed after the comment: {type(exc).__name__}",
                )
        if request.write:
            self._append(
                request, lane, pr, head, superseded_by, outcome, reason, written
            )
        return ModelVerdictRecord(
            lane=lane,
            pr=pr,
            head=head,
            superseded_by=superseded_by,
            verdict=outcome,
            reason=reason,
        )

    def _append(
        self,
        request: ModelLaneVerdictCloseCommand,
        lane: str,
        pr: str,
        head: str,
        superseded_by: str,
        verdict: str,
        reason: str,
        written: list[str],
    ) -> None:
        text = reason.replace("|", "/")
        row = (
            f"{request.now.strftime(_STAMP)} | STATUS | lane={request.lane} | {SRC} | pr={pr} | head={head}"
            f" | superseded-by={superseded_by} | judged-lane={lane} | verdict={verdict} | {text}"
        )
        request_id = str(
            uuid.uuid5(uuid.NAMESPACE_URL, f"lane-verdict-close|{pr}|{head}")
        )
        appender = self._service(ProtocolReadingAppender)
        if appender.append(row + "\n", request_id).ok:
            written.append(row)
