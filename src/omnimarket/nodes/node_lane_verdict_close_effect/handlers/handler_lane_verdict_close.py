# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Close a pull request a lane found superseded, under the landing controller's close rule (OMN-27913).

A lane that finds its draft superseded ends with a TERMINAL carrying ``outcome=superseded``, a
``superseded-by=<repo>#<n>`` cell and a ``head=<sha>`` cell. For a lane whose CLAIM names the
pull request in ``pr=``, this node reads the pull request live and applies the rule of the controller's
``close_superseded_verdict``: close only when the PR is open at the judged
head and either its net diff is empty or the named superseder (never the PR itself) is merged. It then takes
the PR claim, comments the verdict and closes. Each pull request is judged once per head; every close or
refusal writes one STATUS row, and that row is the dedupe record.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta

from omnimarket.models.model_reading import ModelLedgerEvidenceRow
from omnimarket.nodes.node_lane_verdict_close_effect.models import (
    ModelLaneVerdictCloseCommand,
    ModelLaneVerdictCloseResult,
    ModelLivePr,
    ProtocolLaneVerdictCloseSettings,
    ProtocolPrScm,
    ProtocolServiceResolver,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

ACTION = "lane-verdict-close"
_OWNER = "OmniNode-ai"
_EMPTY = {"", "none", "-", "n/a", "null"}
_SHA_RE = re.compile(r"^[0-9a-f]{12,40}$")
_REF_RE = re.compile(r"^(?:[\w.-]+/)?([\w.-]+)#([1-9][0-9]*)$")
_TERMINAL_STATES = frozenset({"CLOSED", "MERGED"})
#: A bot's release-train PR is never closed as superseded (OMN-26516).
_RELEASE_TITLE_PREFIXES = ("chore: release",)
_STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
#: How far before the window a CLAIM or an earlier STATUS row is still read.
_LOOK_BACK = timedelta(days=14)


def _cell(row: ModelLedgerEvidenceRow, name: str) -> str:
    value = row.cells.get(name, "").strip()
    return "" if value.lower() in _EMPTY else value


def full_ref(text: str) -> str | None:
    """``<repo>#<n>`` (or with an owner) as ``OmniNode-ai/<repo>#<n>``, or None when it is neither."""
    match = _REF_RE.match(text.strip())
    if match is None:
        return None
    return f"{_OWNER}/{match.group(1)}#{match.group(2)}"


def _short(ref: str) -> str:
    return ref.split("/", 1)[-1]


def close_superseded_verdict(
    short: str,
    result: dict[str, str],
    pr: ModelLivePr | None,
    superseder_state: str | None,
) -> tuple[str, str]:
    """Whether a superseded verdict may close its PR: the controller's rule, ported (not the controller).

    ``pr`` is one live read; ``superseder_state`` the live state of the ref the lane named. Returns
    ``(verdict, why)``: ``close`` when the PR is open at the head the lane judged and either its net diff
    against its base is empty or the named superseder is merged; ``already_closed`` when it is closed
    already; else ``refuse``. A failed read refuses: nothing is closed on a guess.
    """
    if pr is None:
        return "refuse", "the PR could not be read live"
    state = pr.state.upper()
    if state in _TERMINAL_STATES:
        return "already_closed", f"the PR is {state.lower()}"
    head = result.get("head_sha", "")
    if not _SHA_RE.match(head):
        return "refuse", "the result names no head_sha"
    if not pr.head.startswith(head):
        return "refuse", f"the head moved from {head[:12]} to {pr.head[:12]}"
    if pr.additions == 0 and pr.deletions == 0 and pr.changed_files == 0:
        if pr.author_is_bot and pr.title.lower().startswith(_RELEASE_TITLE_PREFIXES):
            return "refuse", "a release-train PR is not closed as superseded"
        return "close", "its net diff against its base is empty"
    sup = result.get("superseded_by", "")
    if not sup:
        return "refuse", "its diff is not empty and the result names no superseder"
    if sup.lower() == short.lower():
        return "refuse", "the superseder named is the PR itself"
    if (superseder_state or "").upper() != "MERGED":
        return (
            "refuse",
            f"the superseder {sup} is {(superseder_state or 'unreadable').lower()}, not merged",
        )
    return "close", f"superseded by the merged {sup}"


class HandlerLaneVerdictClose:
    """Judge each superseded TERMINAL once per pull request head and close what the rule allows."""

    def __init__(self, container: ProtocolServiceResolver) -> None:
        self._ledger: ProtocolLedgerRowSource = container.get_service(
            ProtocolLedgerRowSource
        )
        self._appender: ProtocolReadingAppender = container.get_service(
            ProtocolReadingAppender
        )
        self._scm: ProtocolPrScm = container.get_service(ProtocolPrScm)
        settings: ProtocolLaneVerdictCloseSettings = container.get_service(
            ProtocolLaneVerdictCloseSettings
        )
        self._lane = settings.lane
        self._clock = settings.now

    def _read(self, row_type: str, since: datetime, lane: str | None = None):  # type: ignore[no-untyped-def]
        return self._ledger.read(
            ModelLedgerQuery(
                since=since,
                until=self._clock() + timedelta(days=1),
                row_type=row_type,
                lane=lane,
            )
        )

    def _judged(self, since: datetime) -> tuple[set[tuple[str, str]], str]:
        read = self._read("STATUS", since - _LOOK_BACK)
        if read.error is not None:
            return set(), read.error
        return (
            {
                (_cell(row, "pr"), _cell(row, "head"))
                for row in read.rows
                if _cell(row, "action") == ACTION
            },
            "",
        )

    def _claimed_pr(self, lane: str, before: datetime, since: datetime) -> str | None:
        read = self._read("CLAIM", since - _LOOK_BACK, lane)
        if read.error is not None:
            return None
        claims = [r for r in read.rows if r.stamp <= before and _cell(r, "pr")]
        if not claims:
            return None
        return full_ref(_cell(max(claims, key=lambda r: r.stamp), "pr"))

    def handle(
        self, request: ModelLaneVerdictCloseCommand
    ) -> ModelLaneVerdictCloseResult:
        terminals = self._read("TERMINAL", request.since)
        if terminals.error is not None:
            return ModelLaneVerdictCloseResult(status="failed", error=terminals.error)
        judged, error = self._judged(request.since)
        if error:
            return ModelLaneVerdictCloseResult(status="failed", error=error)
        closed: list[str] = []
        refused: list[tuple[str, str]] = []
        already: list[str] = []
        skipped: list[str] = []
        would: list[str] = []
        for row in sorted(terminals.rows, key=lambda r: r.stamp):
            lane = _cell(row, "lane")
            sup_cell = _cell(row, "superseded-by")
            head = _cell(row, "head")
            if _cell(row, "outcome").lower() != "superseded" or not (
                lane and sup_cell and head
            ):
                continue
            ref = self._claimed_pr(lane, row.stamp, request.since)
            if ref is None:
                skipped.append(f"{lane}: its CLAIM names no pull request in pr=")
                continue
            if (ref, head) in judged:
                skipped.append(f"{ref}: already judged at {head[:12]}")
                continue
            judged.add((ref, head))
            superseder = full_ref(sup_cell)
            verdict, why = close_superseded_verdict(
                _short(ref),
                {
                    "head_sha": head,
                    "superseded_by": _short(superseder) if superseder else sup_cell,
                },
                self._scm.read_pr(ref),
                self._scm.read_state(superseder) if superseder else None,
            )
            if verdict == "close" and not request.write:
                would.append(ref)
                continue
            if verdict == "close":
                step = self._close(ref, head, why)
                if step:
                    verdict, why = "refuse", step
            if verdict == "close":
                closed.append(ref)
                self._row(request, row, ref, head, "closed", why)
            elif verdict == "already_closed":
                already.append(ref)
                self._row(request, row, ref, head, "already-closed", why)
            else:
                refused.append((ref, why))
                self._row(request, row, ref, head, "refused", why)
        return ModelLaneVerdictCloseResult(
            closed=tuple(closed),
            refused=tuple(refused),
            already_closed=tuple(already),
            skipped=tuple(skipped),
            would_close=tuple(would),
        )

    def _close(self, ref: str, head: str, why: str) -> str:
        """The claim, the comment that names the verdict, then the close. Returns the refusal, or ''."""
        if not self._scm.claim(ref):
            return "the PR claim is not held"
        body = (
            f"Closing {ref} at head {head[:12]}: the lane judged it superseded and the "
            f"close rule holds ({why}). Verdict: close."
        )
        if not self._scm.comment(ref, body):
            return "the verdict comment was not written"
        if not self._scm.close(ref):
            return "the close was not accepted"
        return ""

    def _row(
        self,
        request: ModelLaneVerdictCloseCommand,
        terminal: ModelLedgerEvidenceRow,
        ref: str,
        head: str,
        verdict: str,
        reason: str,
    ) -> None:
        if not request.write:
            return
        stamp = self._clock().strftime(_STAMP_FORMAT)
        text = " ".join(reason.replace("|", "/").split())
        line = (
            f"{stamp} | STATUS | lane={self._lane} | action={ACTION} | pr={ref} | head={head}"
            f" | verdict={verdict} | reason={'-'.join(text.split())[:80]} | for-lane={_cell(terminal, 'lane')}"
            f" | src=lane-verdict-close | {verdict} {ref} at {head[:12]}: {text}"
        )
        request_id = hashlib.sha256(f"{ACTION}|{ref}|{head}".encode()).hexdigest()[:32]
        self._appender.append(line, request_id)


__all__ = ["ACTION", "HandlerLaneVerdictClose", "close_superseded_verdict", "full_ref"]
