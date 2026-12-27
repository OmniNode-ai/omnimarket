# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One look at a finished job text just before its start (OMN-28621).

It writes down what it saw and returns nothing the pass acts on: it can neither stop, delay nor change a
start. ``handle`` judges one frozen input. ``for_run`` gives the pass its object: the start is handed to a
thread the pass never waits for, which reads the switch, judges, and appends one line to a local file, once.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock, Thread
from typing import Any, Protocol
from uuid import uuid4

from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.models.model_rsd_start_papers import (
    ModelEarlyFinding,
    ModelStartPapers,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import NO_PR
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    delivers_of,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    PHASE,
    RULE_VERSION,
    EnumStartLookAnswer,
    ModelStartLookFinding,
    ModelStartLookInput,
    ModelStartLookRow,
    ModelStartLookSettings,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    appended_labels,
    claimed_labels,
    duplicate_label,
    judge_sets,
    unknown_label,
)

#: The settings store record that switches the look on; its only holder.
START_LOOK_OVERLAY = "lane_queue_start_look"
#: The inputs a row names as read or unread.
_INPUTS = (
    "job_text",
    "run_id",
    "attempt",
    "ticket_text",
    "ticket_revision",
    "original_submission",
    "original_order",
    "continued_head",
    "contract_labels",
    "claimed_labels",
    "pending_additions",
    "acceptances",
    "code_commit",
)
#: Early verdicts that say the question could not be answered.
_UNANSWERED = frozenset({"not_scorable", "not_judged"})
_REPAIR = re.compile(r"(?m)^repair-of:[ \t]*\S")
_FENCE = ("```", "~~~")


class ProtocolStartLine(Protocol):
    """The part of a queue line the look reads."""

    @property
    def lane(self) -> str: ...
    @property
    def ticket(self) -> str: ...
    @property
    def pr(self) -> str: ...
    @property
    def brief(self) -> str: ...


def _own_lines(text: str) -> list[str]:
    """The text without fenced examples."""
    kept: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        marker = line.strip()[:3]
        if marker in _FENCE:
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None:
            kept.append(line)
    return kept


def ticket_block(ticket: str, text: str) -> tuple[str | None, str | None]:
    """The ticket text the job text quotes under ``ticket-text: <ticket> read=<time>``, and that time.

    A ``ticket-criteria:`` block is not it: it may quote part of the criteria and names no revision.
    """
    head = re.compile(rf"ticket-text:[ \t]*{re.escape(ticket)}[ \t]+read=(\S+)[ \t]*")
    lines = _own_lines(text)
    for index, line in enumerate(lines):
        if found := head.fullmatch(line):
            quoted: list[str] = []
            for each in lines[index + 1 :]:
                if not each.startswith(">"):
                    break
                quoted.append(each[1:].removeprefix(" "))
            return ("\n".join(quoted), found[1]) if quoted else (None, None)
    return None, None


def code_commit(start: Path) -> str | None:
    """The commit of the checkout ``start`` lies in, read from its files: no process is started."""
    for folder in start.parents:
        marker = folder / ".git"
        if not marker.exists():
            continue
        git = marker
        if marker.is_file():
            git = folder / marker.read_text().removeprefix("gitdir:").strip()
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head
        ref = head.removeprefix("ref:").strip()
        common = git / "commondir"
        shared = git / common.read_text().strip() if common.is_file() else git
        for base in (git, shared):
            if (base / ref).is_file():
                return (base / ref).read_text().strip()
        for line in (shared / "packed-refs").read_text().splitlines():
            if line.endswith(f" {ref}"):
                return line.split()[0]
        return None
    return None


def _convert(findings: Sequence[Any]) -> tuple[ModelStartLookFinding, ...]:
    """The early check's findings as the row holds them."""
    return tuple(
        ModelStartLookFinding(
            question="difference",
            verdict=found.verdict.value,
            labels=found.labels,
            reason=found.reason,
        )
        for found in findings
    )


def judge_difference(
    request: ModelStartLookInput,
) -> tuple[ModelStartLookFinding, ...]:
    reference: tuple[str, ...] | None = None
    if request.contract_labels is not None:
        reference = request.contract_labels
    elif not request.continued:
        reference = request.original_order
    if reference is None or request.claimed_labels is None:
        return (
            ModelStartLookFinding(
                question="difference",
                verdict="not_judged",
                labels=(),
                reason="no reference or no claimed labels to judge against",
            ),
        )
    claimed = request.claimed_labels
    common = tuple(label for label in claimed if label in reference)
    extras = tuple(label for label in claimed if label not in reference)
    missing = tuple(label for label in reference if label not in claimed)
    appended = request.pending_additions or ()
    if not extras and not missing:
        return _convert(judge_sets(claimed, reference, appended, None))
    findings: list[ModelStartLookFinding] = []
    if extras:
        findings.extend(_convert(judge_sets(claimed, common, appended, None)))
    if missing and (not request.repair_declared or not common):
        findings.extend(_convert(judge_sets(common, reference, (), None)))
    elif missing:
        acceptances = request.acceptances or ()
        unproven: list[str] = []
        for label in missing:
            proven = any(
                acc.label == label
                and acc.accepted_by != request.lane
                and (
                    (
                        request.continued_head is not None
                        and acc.accepted_head == request.continued_head
                    )
                    or acc.covered_changed_since is False
                )
                for acc in acceptances
            )
            if not proven:
                unproven.append(label)
        if not unproven:
            findings.extend(
                _convert(
                    judge_sets(
                        common, reference, (), "repair with a current acceptance"
                    )
                )
            )
        else:
            findings.append(
                ModelStartLookFinding(
                    question="difference",
                    verdict="not_judged",
                    labels=tuple(unproven),
                    reason="acceptance is not proven for the missing labels",
                )
            )
    return tuple(findings)


def _answer(findings: tuple[ModelStartLookFinding, ...]) -> EnumStartLookAnswer:
    verdicts = {finding.verdict for finding in findings}
    if "contradiction" in verdicts:
        return EnumStartLookAnswer.NAMED
    if "not_judged" in verdicts:
        return EnumStartLookAnswer.NOT_JUDGED
    if "pending" in verdicts:
        return EnumStartLookAnswer.PENDING
    return EnumStartLookAnswer.CLEAN


def ticket_label_findings(
    job_id: str,
    job_text: str | None,
    ticket_text: str | None,
    ticket_revision: str | None,
) -> tuple[ModelEarlyFinding, ...]:
    """The two questions that need only the job's text and the ticket, for a caller that holds no other paper."""
    papers = ModelStartPapers(
        job_id=job_id,
        job_text=job_text,
        ticket_text=ticket_text,
        ticket_revision=ticket_revision,
    )
    return (*duplicate_label(papers), *unknown_label(papers))


class HandlerStartLook:
    """One frozen start in, the row of what the look saw out."""

    def handle(self, request: ModelStartLookInput) -> ModelStartLookRow:
        commit = self._commit()
        held = {
            name: getattr(request, name) is not None
            for name in _INPUTS
            if name != "code_commit"
        }
        held["code_commit"] = commit is not None
        text = (
            None
            if request.job_text is None
            else request.job_text.decode("utf-8", errors="replace")
        )
        findings = (
            *(
                ModelStartLookFinding(
                    question=found.question.value,
                    verdict="not_judged"
                    if found.verdict.value in _UNANSWERED
                    else found.verdict.value,
                    labels=found.labels,
                    reason=found.reason,
                )
                for found in ticket_label_findings(
                    request.lane,
                    text,
                    request.ticket_text,
                    request.ticket_revision,
                )
            ),
            *judge_difference(request),
        )
        return self._row(request, held, commit, findings, _answer(findings))

    @staticmethod
    def _commit() -> str | None:
        try:
            return code_commit(Path(__file__))
        except OSError:
            return None

    @staticmethod
    def _row(
        request: ModelStartLookInput,
        held: Mapping[str, bool],
        commit: str | None,
        findings: tuple[ModelStartLookFinding, ...],
        answer: EnumStartLookAnswer,
    ) -> ModelStartLookRow:
        return ModelStartLookRow(
            invocation_id=request.invocation_id,
            lane=request.lane,
            ticket=request.ticket,
            run_id=request.run_id,
            attempt=request.attempt,
            text_sha256=None
            if request.job_text is None
            else hashlib.sha256(request.job_text).hexdigest(),
            rule_version=RULE_VERSION,
            code_commit=commit,
            phase=PHASE,
            looked_at=datetime.now(UTC),
            inputs_read=tuple(name for name in _INPUTS if held[name]),
            inputs_unread=tuple(name for name in _INPUTS if not held[name]),
            findings=findings,
            answer=answer,
        )

    def unjudged(self, request: ModelStartLookInput, why: str) -> ModelStartLookRow:
        """The row of a start the look could not judge inside its limits."""
        commit = self._commit()
        held = {
            name: getattr(request, name) is not None
            for name in _INPUTS
            if name != "code_commit"
        }
        held["code_commit"] = commit is not None
        finding = ModelStartLookFinding(
            question="limits", verdict="not_judged", reason=why
        )
        return self._row(
            request, held, commit, (finding,), EnumStartLookAnswer.NOT_JUDGED
        )

    def for_run(
        self, rows_file: Path, environ: Mapping[str, str], run_id: str
    ) -> StartLookRun:
        return StartLookRun(self, rows_file, dict(environ), run_id)


class StartLookRun:
    """The looks of one pass. Its methods read nothing but the job text file, and wait for nothing."""

    def __init__(
        self,
        handler: HandlerStartLook,
        rows_file: Path,
        environ: dict[str, str],
        run_id: str,
    ) -> None:
        self._handler = handler
        self._rows_file = rows_file
        self._environ = environ
        self._run_id = run_id
        self._attempts: dict[str, int] = {}
        self._seen: set[tuple[str, str]] = set()
        self._reading = Lock()
        self._settings: ModelStartLookSettings | None = None
        self._read = False
        self.threads: list[Thread] = []

    def attempt(self, lane: str, number: int) -> None:
        """Which send of its line the next start of ``lane`` is."""
        self._attempts[lane] = number

    def seen(self, line: ProtocolStartLine, task: Path) -> None:
        """Take the finished text of one start and hand it on. A second receipt of the same start adds nothing."""
        text = task.read_bytes()
        receipt = (line.lane, hashlib.sha256(text).hexdigest())
        if receipt in self._seen:
            return
        self._seen.add(receipt)
        thread = Thread(
            target=self._look,
            args=(line, text, self._attempts.get(line.lane), time.monotonic()),
            daemon=True,
        )
        self.threads.append(thread)
        thread.start()

    def _switch(self) -> ModelStartLookSettings | None:
        """The settings record, read once a pass; unread or not enabled is off, said once."""
        with self._reading:
            if not self._read:
                self._read = True
                try:
                    found = load_store_setting(
                        START_LOOK_OVERLAY, ModelStartLookSettings, self._environ
                    )
                except Exception as exc:
                    self._say(f"off: {type(exc).__name__}: {exc}")
                else:
                    if found.enabled:
                        self._settings = found
                    else:
                        self._say("off: not enabled")
            return self._settings

    @staticmethod
    def _say(what: str) -> None:
        sys.stderr.write(f"lane-queue START-LOOK {what}\n")

    def _input(
        self, line: ProtocolStartLine, text: bytes, attempt: int | None
    ) -> ModelStartLookInput:
        words = text.decode("utf-8", errors="replace")
        ticket_text, revision = ticket_block(line.ticket, words)
        return ModelStartLookInput(
            invocation_id=uuid4(),
            lane=line.lane,
            ticket=line.ticket,
            run_id=self._run_id,
            attempt=attempt,
            job_text=text,
            original_submission=line.brief,
            original_order=delivers_of(line.brief) or None,
            continued=line.pr != NO_PR,
            claimed_labels=claimed_labels(words) or None,
            pending_additions=appended_labels(words),
            repair_declared=any(map(_REPAIR.match, _own_lines(words))),
            ticket_text=ticket_text,
            ticket_revision=revision,
        )

    def _look(
        self,
        line: ProtocolStartLine,
        text: bytes,
        attempt: int | None,
        began: float,
    ) -> None:
        """Judge one start and write its row. Whatever fails here, the start has no row and the pass goes on."""
        try:
            settings = self._switch()
            if settings is None:
                return
            request = self._input(line, text, attempt)
            if len(text) > settings.max_text_bytes:
                row = self._handler.unjudged(request, "text over the size limit")
            else:
                row = self._handler.handle(request)
                spent = (time.monotonic() - began) * 1000
                if spent > settings.max_look_milliseconds:
                    row = self._handler.unjudged(request, "over the time limit")
            self._append(row, settings.max_rows_file_bytes)
        except Exception as exc:
            self._say(f"{line.lane} no row: {type(exc).__name__}: {exc}")

    def _append(self, row: ModelStartLookRow, limit: int) -> None:
        """One write, not retried: a full or failing store loses this row and nothing else."""
        data = (row.model_dump_json() + "\n").encode()
        opened = os.open(
            self._rows_file,
            os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK,
            0o600,
        )
        try:
            if os.fstat(opened).st_size + len(data) > limit:
                self._say("the row file is at its size limit: no row")
                return
            os.write(opened, data)
        finally:
            os.close(opened)


__all__ = ["HandlerStartLook", "StartLookRun", "code_commit", "ticket_block"]
