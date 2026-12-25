# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The friction guard, ported into the reducer's judge (OMN-19609; the rule is OMN-18274).

Three obligations. A TERMINAL row answers the friction question (``friction=none`` or
``friction=<one line>``). A FRICTION row carries a lane, an OMN ticket (``ticket=``, ``tickets=`` or
``existing=``) and a cost estimate. A ``friction=`` other than none names a FRICTION row of the same lane
that exists: in the payload, in the rows before it, or (only on a miss) in the older history the caller
resolves through ``archived_friction``. Amendment verbs and row content are not judged. The refusal text
and its rule name are the file judge's.
"""

from __future__ import annotations

import re
from collections.abc import Callable

__all__ = [
    "friction_field",
    "is_friction_row",
    "is_terminal_row",
    "refusal_for_payload",
    "row_lane",
]

# A stamped ledger row, with the optional bullet the older shapes carry.
_ROW_PREFIX = r"^\s*(?:[-*]\s+)?"
_STAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z"

# The TERMINAL verb may sit in the second pipe field (the modern shape,
# `<ts> | TERMINAL | lane=...`) or after up to four leading columns (the legacy
# handle/ticket shape, `<ts> | <handle> | <ticket> | TERMINAL | ...`). Both are
# live. `(?![A-Za-z-])` is the whole carve-out for the amendment verbs: it
# admits `TERMINAL` and `TERMINAL lane=...` (a live shape with no pipe after the
# verb) while excluding `TERMINAL-CORRECTION` and its siblings.
#
# Measured against the live ROLLING_WORK_LEDGER.md on 2026-09-13: 1,632 rows
# match, zero of which are prose. 1,186 rows mentioning the word TERMINAL in
# free text ("the TERMINAL row is still owed", "terminal chain") are correctly
# left unmatched, because the verb must lead a pipe field of a stamped row.
# Precision is the binding constraint here: a false positive REFUSES a peer
# lane's routine write.
TERMINAL_ROW_PATTERN = re.compile(
    _ROW_PREFIX + _STAMP + r"\s*(?:\|[^|\n]*){0,4}\|\s*TERMINAL(?![A-Za-z-])"
)

# FRICTION is only ever the row CLASS -- the second pipe field. The trailing
# `\|` requirement keeps the class field bounded and, with `(?![A-Za-z-])`,
# excludes `FRICTION-CORRECTION`. Measured live: 237 rows match, 2 corrections
# are excluded.
FRICTION_ROW_PATTERN = re.compile(
    _ROW_PREFIX + _STAMP + r"\s*\|\s*FRICTION(?![A-Za-z-])\s*\|"
)

# The row's own field-2 class token, precise (no legacy slop): `<ts> | TOKEN |
# ...` or `<ts> | TOKEN` at end of line. Used only to VETO a TERMINAL_ROW_PATTERN
# hit, never to grant one -- see _has_other_explicit_type below.
_FIELD2_TYPE_PATTERN = re.compile(
    _ROW_PREFIX + _STAMP + r"\s*\|\s*([A-Z][A-Z0-9_-]*)\b"
)

# The eleven canonical row types (OMN-19256 ruling 2026-09-23T13:20:11Z), minus
# TERMINAL itself. TERMINAL_ROW_PATTERN's {0,4}-field slop exists for the legacy
# handle/ticket shape (`<ts> | <handle> | <ticket> | TERMINAL | ...`), where the
# skipped fields are short identifiers, never another row's own explicit class
# word. A FRICTION row's free-text body can start with the plain-English word
# "TERMINAL" right after its own pipe, which the slop cannot tell apart from the
# legacy verb position on sight alone (measured live 2026-09-28, ledger:13169).
# Field 2 cannot lie about the row's own class, so when it names a different
# canonical type outright, that settles it and the TERMINAL hit is vetoed.
_OTHER_EXPLICIT_TYPES = frozenset(
    {
        "CLAIM",
        "STATUS",
        "FRICTION",
        "CORRECTION",
        "RULING",
        "OPERATOR-CONSENT",
        "MSG",
        "ACK",
        "HOLD",
        "RELEASE",
    }
)


def _has_other_explicit_type(line: str) -> bool:
    match = _FIELD2_TYPE_PATTERN.match(line)
    return match is not None and match.group(1) in _OTHER_EXPLICIT_TYPES


LANE_FIELD_PATTERN = re.compile(r"(?:^|\|)\s*lane\s*=\s*([^|\n]*)", re.IGNORECASE)
FRICTION_FIELD_PATTERN = re.compile(
    r"(?:^|\|)\s*friction\s*=\s*([^|\n]*)", re.IGNORECASE
)

# OMN-18274 AC-1 names `ticket=` (fresh) and `existing=` (already filed).
# `tickets=` is the live plural shape and is accepted on the same terms. The
# value must actually be an OMN id -- an empty or prose value is not a citation.
TICKET_FIELD_PATTERN = re.compile(
    r"(?:^|\|)\s*(?:tickets?|existing)\s*=\s*[^|\n]*?\bOMN-\d+\b", re.IGNORECASE
)

# A cost estimate in either of the two live phrasings. The field form
# (`cost=~15 lane-minutes`, `COST: ~2 lane-hours`) requires a digit in the value
# so a bare `cost=unknown` ritual does not satisfy it. The bare-duration form
# accepts the prose shape live rows use ("roughly 20 lane-minutes lost", "~5 min
# lost locating a contract file").
#
# `(?<![\w-])` on the duration form is load-bearing: without it the `18274` in
# this ticket's own id, or a `#1248` pull-request number, could be read as a
# quantity. A ticket id is a number next to a word, and a number next to a word
# is not a duration.
COST_FIELD_PATTERN = re.compile(r"(?:^|\|)\s*costs?\s*[:=]\s*[^|\n]*?\d", re.IGNORECASE)
COST_INLINE_PATTERN = re.compile(r"\bcosts?\s*[:=]\s*[^|\n]{0,80}?\d", re.IGNORECASE)
COST_DURATION_PATTERN = re.compile(
    r"(?<![\w-])~?\s*<?\s*\d+(?:\.\d+)?(?:\s*[-\u2013]\s*\d+(?:\.\d+)?)?\s*"
    r"(?:lane-)?(?:hours?|hrs?|minutes?|mins?)\b",
    re.IGNORECASE,
)

NO_FRICTION_VALUES = frozenset({"none", "no", "nil", "n/a"})


def is_terminal_row(line: str) -> bool:
    """True if `line` is a lane-closing TERMINAL row -- either live shape, and
    never an amendment verb or a prose mention. See TERMINAL_ROW_PATTERN. A row
    whose own field-2 class token names a different canonical row type is never
    TERMINAL, regardless of what its free text says next (_has_other_explicit_type)."""
    if _has_other_explicit_type(line):
        return False
    return TERMINAL_ROW_PATTERN.match(line) is not None


def is_friction_row(line: str) -> bool:
    """True if `line` is a FRICTION-classed row -- never FRICTION-CORRECTION,
    and never a row that merely mentions the word."""
    return FRICTION_ROW_PATTERN.match(line) is not None


def row_lane(line: str) -> str:
    """The row's declared lane, or "" when it declares none."""
    match = LANE_FIELD_PATTERN.search(line)
    return match.group(1).strip() if match else ""


def friction_field(line: str) -> str | None:
    """The row's `friction=` value verbatim, or None when the field is absent.
    An empty string is returned for a present-but-empty field, which the caller
    treats as absent -- `friction=` on its own answers nothing."""
    match = FRICTION_FIELD_PATTERN.search(line)
    return match.group(1).strip() if match else None


def _declares_no_friction(value: str) -> bool:
    return value.strip().lower().rstrip(".") in NO_FRICTION_VALUES


def _has_cost_estimate(line: str) -> bool:
    return bool(
        COST_FIELD_PATTERN.search(line)
        or COST_INLINE_PATTERN.search(line)
        or COST_DURATION_PATTERN.search(line)
    )


def terminal_row_reason(line: str) -> str | None:
    """Obligation 1. None when the row answers the friction question."""
    value = friction_field(line)
    if value:
        return None
    absent = (
        "no friction= field at all" if value is None else "an empty friction= field"
    )
    return (
        f"TERMINAL row carries {absent} (OMN-18274). Every lane-closing row must "
        "answer the friction question, because a lane that says nothing is "
        "indistinguishable from a lane that hit nothing -- 231 of 237 FRICTION "
        "rows in the 2026-09-13 trend report were one backfill for exactly this "
        "reason. Add 'friction=none' when the lane hit nothing worth recording, "
        "or 'friction=<one line>' naming the FRICTION row(s) this lane appended"
    )


def friction_row_reason(line: str) -> str | None:
    """Obligation 2. None when the row carries lane, ticket and cost."""
    missing: list[str] = []
    if not row_lane(line):
        missing.append("a 'lane=<lane>' field naming the lane that hit it")
    if not TICKET_FIELD_PATTERN.search(line):
        missing.append(
            "a 'ticket=OMN-nnnn' field naming the ticket filed for it, or "
            "'existing=OMN-nnnn' naming the already-filed ticket that covers the "
            "same defect class (second occurrence files a ticket)"
        )
    if not _has_cost_estimate(line):
        missing.append(
            "a cost estimate -- 'cost=~15 lane-minutes', 'cost=~2 lane-hours' or "
            "an equivalent duration in the body; a friction corpus with no costs "
            "cannot rank anything"
        )
    if not missing:
        return None
    return "FRICTION row is missing " + " and ".join(missing) + " (OMN-18274)"


def _citation_reason(
    line: str,
    payload_friction: list[str],
    existing_friction: list[str],
    archived_friction: Callable[[str], bool] | None,
) -> str | None:
    """Obligation 3. A cited friction claim must resolve to a real row."""
    value = friction_field(line)
    if not value or _declares_no_friction(value):
        return None
    lane = row_lane(line)
    if not lane:
        # No lane to resolve against; any FRICTION row in the same payload is
        # the most this can honestly check.
        if payload_friction:
            return None
        return (
            "TERMINAL row asserts friction but no FRICTION row accompanies it, "
            "and the row declares no 'lane=' to resolve one by (OMN-18274). "
            "Append the FRICTION row -- lane, ticket and cost -- in the same "
            "payload, or record 'friction=none'"
        )
    for candidate in payload_friction + existing_friction:
        if row_lane(candidate) == lane:
            return None
    # OMN-20864: only consult archive rolls when the payload and live ledger miss the lane.
    if archived_friction is not None and archived_friction(lane):
        return None
    return (
        f"TERMINAL row asserts friction ('friction={value}') but no FRICTION row "
        f"for lane '{lane}' exists in this payload, in the ledger or in its archive rolls "
        "(OMN-18274). "
        "A friction sentence in a TERMINAL row is prose that only a regular "
        "expression can find; the FRICTION row is the durable record. Append it "
        "first -- '<ts> | FRICTION | lane=<lane> | ticket=OMN-nnnn | "
        "cost=<estimate> | <what happened>' -- or record 'friction=none'"
    )


def refusal_for_payload(
    payload: str,
    existing: str,
    ledger_name: str,
    *,
    archived_friction: Callable[[str], bool] | None = None,
) -> str | None:
    """The refusal for `payload`, or None when every row in it conforms.

    `existing` is the ledger's current text, read by the caller inside the held
    lock; `ledger_name` is the repo-relative name the refusal cites so a lane
    copying it never pastes a machine-local absolute path.
    `archived_friction` resolves a lane only when no payload or live FRICTION row matches it.
    """
    payload_lines = payload.splitlines()
    payload_friction = [line for line in payload_lines if is_friction_row(line)]
    existing_friction = [
        line for line in existing.splitlines() if is_friction_row(line)
    ]

    reasons: list[str] = []
    for index, line in enumerate(payload_lines, start=1):
        reason: str | None = None
        if is_friction_row(line):
            reason = friction_row_reason(line)
        elif is_terminal_row(line):
            reason = terminal_row_reason(line) or _citation_reason(
                line, payload_friction, existing_friction, archived_friction
            )
        if reason is not None:
            reasons.append(f"line {index} ({reason}): {line.strip()[:160]}")

    if not reasons:
        return None
    joined = "; ".join(reasons)
    return (
        f"OMN-18274 friction guard rejected append to {ledger_name} -- {joined}. "
        "Nothing was written; fix the row and re-run."
    )
