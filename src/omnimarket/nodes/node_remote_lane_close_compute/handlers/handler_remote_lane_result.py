# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a finished remote lane closes (OMN-20669).

A port of the remote-lane runner's ``closing_outcome`` and the readers under it. An
engine failure stays ``failed``; a clean exit whose last DELEGATION line does not
close the lane is ``rejected-no-delegation``; otherwise the outcome is the one the
final report declares on a ``LANE_RESULT`` or ``TERMINAL`` line (or in a JSON report),
and anything missing, quoted inside a fence or contradictory is ``unknown``. A sentence
that begins with ``TERMINAL`` and holds no row cell declares nothing. A clean
exit alone never proves the work is done.
"""

from __future__ import annotations

import json
import re
from typing import Any

from omnimarket.models.remote_lane_close import (
    FAILED_OUTCOME,
    LANE_OUTCOMES,
    REJECTED_OUTCOME,
    ModelRemoteLaneNeedsPolicy,
    ModelRemoteLaneResult,
    ModelRemoteLaneResultRequest,
)
from omnimarket.nodes.node_remote_lane_close_compute.overlay import load_needs_policy

from .delegation_observed import (
    NOT_OBSERVED_PROBLEM,
    brief_has_delegation_step,
    declared_not_attempted,
    delegate_calls,
)
from .exemplar_graph_cell import (
    FINISHING_OUTCOMES,
    NO_CELL_PROBLEM,
    code_lane,
    exemplar_graph_cells,
)
from .first_turn_context import first_turn_context
from .lane_needs import lane_needs, report_text
from .receipt_usage import receipt_usage

DELEGATION_LINE_RE = re.compile(r"^[^\S\r\n]*`?DELEGATION[^\S\r\n]+(.*)$", re.M)
DELEGATION_REASON_RE = re.compile(
    r"no-text-or-code|read-only-lane|not-attempted:[A-Za-z0-9._-]+|route-refused:[A-Za-z0-9._-]+|route-unavailable:[A-Za-z0-9._:-]+"
)
DELEGATION_KEYS = frozenset(
    {"delegated", "runs", "codex", "lab", "glm", "jev", "reason", "delegation_reason"}
)
DECLARATION_RE = re.compile(r"^(?:LANE_RESULT|TERMINAL)(?:\s|$)")
ROW_CELL_RE = re.compile(r"\||[A-Za-z_][A-Za-z0-9_-]*=")
OUTCOME_CELL_RE = re.compile(r"(?:^|[\s|])outcome=([^\s|]+)")
WITHDRAWN_BY_CELL_RE = re.compile(r"(?:^|[\s|])withdrawn-by=([^\s|]+)")
MESSAGE_STAMP_RE = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z(?:-[A-Za-z0-9][A-Za-z0-9_.:-]*)?"
)
# A final message that says the lane is waiting on a background task or a notification.
WAITING_RE = re.compile(
    r"background|(?:i['\u2019]ll|i will|will|to) be notified|notified (?:when|once)|notification"
    r"|waiting (?:for|on) (?:the |a |ci|it|its|them|that|this)",
    re.I,
)
HANDOFF_ID_RE = re.compile(
    r"\bmsg=\S|\bhanded-off=|\bhandoff id\b|\bid=[0-9A-Za-z]|\bHanded \S+#\d+", re.I
)


def parse_delegation_line(final_message: str | None) -> dict[str, str]:
    """The key=value cells of the last DELEGATION line; extra cells and prose are ignored."""
    found = DELEGATION_LINE_RE.findall(final_message or "")
    cells: dict[str, str] = {}
    for token in found[-1].split() if found else []:
        key, sep, value = token.partition("=")
        if sep and key in DELEGATION_KEYS:
            name = "reason" if key == "delegation_reason" else key
            cells[name] = value.strip("`").rstrip("`,;.")
    return cells


def delegation_problem(
    final_message: str | None, reasons: tuple[str, ...]
) -> str | None:
    """Why the last DELEGATION line does not close the lane, or None when it does."""
    cells = parse_delegation_line(final_message)
    try:
        count = int(cells.get("delegated", ""))
    except ValueError:
        return "no DELEGATION line in the final message"
    if count > 0:
        if any(
            cells.get(key, "") not in {"", "none"} for key in ("runs", "codex", "jev")
        ):
            return None
        return f"DELEGATION delegated={count} names no runs= (or codex=/jev=) ids"
    reason = cells.get("reason", "")
    if DELEGATION_REASON_RE.fullmatch(reason):
        return None
    return (
        f"DELEGATION delegated=0 reason={reason[:60] or 'none'} is not one of "
        + ", ".join(reasons)
    )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate result key")
        obj[key] = value
    return obj


def _declares(line: str) -> bool:
    """Whether a stripped, unfenced report line is a declaration of the closing row.

    A LANE_RESULT line always is one. A line that begins with TERMINAL is one only
    when it is shaped as a row: it holds a ``key=`` cell or a ``|`` separator.
    Without either it is an ordinary sentence and declares nothing (OMN-28838).
    """
    if not DECLARATION_RE.match(line):
        return False
    return not line.startswith("TERMINAL") or bool(ROW_CELL_RE.search(line))


def _declared(value: object) -> str:
    return value if isinstance(value, str) and value in LANE_OUTCOMES else "unknown"


def final_lane_outcome(final_message: str | None) -> str:
    """The outcome the final report declares; prose and quoted examples declare none."""
    report = DELEGATION_LINE_RE.split(final_message or "", maxsplit=1)[0].strip()
    try:
        data = json.loads(report, object_pairs_hook=_unique_object)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        return _declared(data.get("outcome"))
    declarations: list[str] = []
    fence: str | None = None
    for raw in report.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is not None:
            continue
        if _declares(line):
            values = OUTCOME_CELL_RE.findall(line)
            value = values[0].rstrip(".,;") if len(values) == 1 else "unknown"
            declarations.append(_declared(value))
        elif line.startswith("{"):
            try:
                obj = json.loads(line, object_pairs_hook=_unique_object)
            except (ValueError, TypeError):
                declarations.append("unknown")
                continue
            declarations.append(
                _declared(obj.get("outcome") if isinstance(obj, dict) else None)
            )
    distinct = set(declarations)
    return distinct.pop() if len(distinct) == 1 else "unknown"


def final_lane_withdrawn_by(final_message: str | None) -> str | None:
    """Copy an unambiguous citation from the same unfenced declarations as the outcome.

    A missing, unsafe or contradictory citation stays absent; S8 then sees the
    withdrawn outcome without authority instead of losing the stop as unknown.
    """
    if final_lane_outcome(final_message) != "withdrawn":
        return None
    report = DELEGATION_LINE_RE.split(final_message or "", maxsplit=1)[0].strip()
    try:
        data = json.loads(report, object_pairs_hook=_unique_object)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, dict):
        citation = data.get("withdrawn-by")
        return (
            citation
            if isinstance(citation, str) and MESSAGE_STAMP_RE.fullmatch(citation)
            else None
        )
    citations: list[str | None] = []
    fence: str | None = None
    for raw in report.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            marker = line[:3]
            if fence is None:
                fence = marker
            elif fence == marker:
                fence = None
            continue
        if fence is not None:
            continue
        if _declares(line):
            found = WITHDRAWN_BY_CELL_RE.findall(line)
            citations.append(found[0].rstrip(".,;") if len(found) == 1 else None)
        elif line.startswith("{"):
            try:
                obj = json.loads(line, object_pairs_hook=_unique_object)
            except (ValueError, TypeError):
                return None
            cited = obj.get("withdrawn-by") if isinstance(obj, dict) else None
            citations.append(cited if isinstance(cited, str) else None)
    distinct = set(citations)
    if len(distinct) != 1:
        return None
    citation = distinct.pop()
    return (
        citation
        if isinstance(citation, str) and MESSAGE_STAMP_RE.fullmatch(citation)
        else None
    )


def waiting_on_background(final_message: str | None) -> bool:
    """True when the final text reads as waiting on a background task and names no handoff."""
    text = final_message or ""
    return bool(WAITING_RE.search(text)) and not HANDOFF_ID_RE.search(text)


class HandlerRemoteLaneResult:
    """Decide how a finished remote lane closes from its exit code and final message."""

    def __init__(self, needs_policy: ModelRemoteLaneNeedsPolicy | None = None) -> None:
        self._needs_policy = needs_policy or load_needs_policy()

    def handle(self, request: ModelRemoteLaneResultRequest) -> ModelRemoteLaneResult:
        message = request.final_message
        problem = delegation_problem(message, request.delegation_reasons)
        declared = final_lane_outcome(message)
        if request.engine_exit_code != 0:
            outcome = FAILED_OUTCOME
        elif problem is not None:
            outcome = REJECTED_OUTCOME
        else:
            outcome = declared
        carried, findings, step_cells = exemplar_graph_cells(message)
        if (
            outcome in FINISHING_OUTCOMES and not carried and code_lane(request.brief)
        ):  # OMN-24686: a code lane copies an exemplar and queries the graph, and says so
            outcome, problem = "partial", NO_CELL_PROBLEM
        calls = delegate_calls(request.engine_output)
        if (
            outcome in FINISHING_OUTCOMES
            and calls == 0
            and declared_not_attempted(parse_delegation_line(message))
            and brief_has_delegation_step(request.brief)
        ):  # OMN-27914: the brief asks for a delegate call, the lane says it made none, the engine output shows none
            outcome, problem = "partial", NOT_OBSERVED_PROBLEM
        usage = receipt_usage(
            request.engine, request.engine_output, request.brief, request.wall_seconds
        )
        withdrawn_by = final_lane_withdrawn_by(message)
        ledger_cells = {
            key: value
            for key in ("contract_id", "attempt_id")
            if (value := getattr(usage, key)) is not None
        }
        if calls is not None:
            ledger_cells["delegate_calls"] = str(calls)
        if withdrawn_by is not None:
            ledger_cells["withdrawn-by"] = withdrawn_by
        ledger_cells.update(
            step_cells
        )  # the cells ride to the TERMINAL, not only in findings
        needs = lane_needs(message, outcome, self._needs_policy)
        report = report_text(message, self._needs_policy)
        if needs is not None:
            ledger_cells["needs"] = needs.cell
        if report:
            ledger_cells["report"] = report
        return ModelRemoteLaneResult(
            outcome=outcome,
            problem=problem,
            declared_outcome=declared,
            findings=findings,
            delegation=parse_delegation_line(message),
            waiting_on_background=waiting_on_background(message),
            usage=usage,
            first_turn_context=first_turn_context(
                request.engine_output, request.brief or None
            ),
            withdrawn_by=withdrawn_by,
            ledger_cells=ledger_cells,
            needs=needs,
            report_text=report,
        )
