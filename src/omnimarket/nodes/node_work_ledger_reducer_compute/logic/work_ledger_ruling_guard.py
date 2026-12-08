# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ruling guard, ported into the reducer's judge (OMN-19609; the rule is OMN-18258).

A RULING row names a subject (its ``ticket=`` cell, or a leading ticket id after ``lane=``). A subject
that carries an unacknowledged ruling inside the in-flight horizon is closed to a second one, unless the
new row says it continues that ruling (``amends=``, ``extends=``, ``supersedes=``). An acknowledgement is
a row citing the ruling by ``acks=``, ``ruling=``, ``consent=`` or an ACK's bare ``re=<stamp>``. The
refusal text and its rule name are the file judge's, so the shadow, the replay and the writer that runs
without the file judge compare verdicts by rule name.

The guard is state-dependent: the caller hands it the ledger rows before the payload. It enforces
sequencing, not authority: no row proves which ruling is right.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

# How long a ruling stays "in flight".
#
# The defect is two rulings issued on one subject WHILE THE FIRST IS STILL IN
# FLIGHT (the OMN-18209 flips were 15 and 40 minutes apart). In flight is a live
# condition, not a permanent one. Without a horizon every historical
# unacknowledged ruling would close its subject forever, and the plan names that
# exact risk: "a refusal whose release path is undefined converts a collision
# into a stall". A day is long enough that a same-session or overnight-handover
# collision is caught, and short enough that last month's ruling does not block
# this month's.
IN_FLIGHT_HORIZON_HOURS = 24

# Row classes that appear as the second pipe-field of a ledger row. Reading a
# declared field rather than searching the text is what keeps this guard off
# rule-15's rake: a row whose BODY discusses a ruling is not a ruling.
ROW_CLASSES = frozenset(
    {
        "ACK",
        "BLOCKED",
        "CLAIM",
        "CORRECTION",
        "FRICTION",
        "HOLD",
        "MSG",
        "NOTE",
        "OPERATOR-CONSENT",
        "PROGRESS",
        "RELEASE",
        "RULING",
        "STATUS",
        "TERMINAL",
    }
)

TICKET_RE = re.compile(r"\bOMN-\d+\b")
STAMP_RE = re.compile(r"^\s*-?\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z)")

# Fields that carry the row's SUBJECT.
SUBJECT_FIELD_RE = re.compile(r"^\s*tickets?\s*=", re.IGNORECASE)
# Fields that carry a POINTER to another row. Ids inside these are never the
# subject -- treating them as one is how the gate would start refusing rows for
# citing their own authority, which teaches lanes the refusal is noise.
POINTER_FIELD_RE = re.compile(
    r"^\s*(acks|amends|extends|supersedes|ruling|rulings|consent|claim|closes[-_]claim|"
    r"closes|cites|related|parent|authority)\s*=",
    re.IGNORECASE,
)
LANE_FIELD_RE = re.compile(r"^\s*lane\s*=", re.IGNORECASE)
# A bare (unlabelled) subject field DECLARES its subject by leading with it:
# `| OMN-18164 tfvars pin (...)`. A field that merely mentions a ticket part-way
# through is prose -- `| ratifies the OMN-18012 chain-B outcome ...`, `| operator,
# 2026-09-08T10:55:59Z, firm, amends the ... OMN-17291 ...`. Measured against the
# live ledger, accepting prose as a subject declaration produced seven refusals
# where the defect accounts for two; requiring the id to lead the field is the
# discriminator that separates them.
BARE_SUBJECT_RE = re.compile(r"^\s*(OMN-\d+)(?:\s*[/,]\s*OMN-\d+)*\b")

# A citation to another ledger row, by <path>:<line> or by the cited row's own
# timestamp. Both shapes are live in the real file.
# Any `<path>:<line>` pair. The path is compared against the ledger the guard
# was handed, by basename, rather than against a hardcoded filename -- a guard
# that only recognised citations to one spelling of one file would silently stop
# resolving acknowledgements on any other ledger, and silently means the second
# ruling lands.
LINE_CITATION_RE = re.compile(r"([\w./\-]+|<ledger>)\s*:\s*(\d+)")
STAMP_CITATION_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z)")

# Citation fields that count as an acknowledgement of the row they name. `acks=`
# is the explicit form. `ruling=` and `consent=` are already live vocabulary for
# a lane citing a ruling as the authority it is working under -- a lane that
# cites a ruling has manifestly received it, so demanding a separate row for
# that case would be ceremony rather than evidence.
ACK_FIELD_RE = re.compile(
    r"^\s*(acks|acknowledges|ruling|rulings|consent)\s*=", re.IGNORECASE
)

# The canonical ACK row (OMN-19256) names what it acknowledges with `re=`. A
# RULING has no id, so an ACK of one carries the ruling's own timestamp, bare.
# Only the bare form counts: `re=<ts>-<lane>` is a message id, and reading the
# timestamp out of it would let an ACK of a message acknowledge any ruling that
# happened to land in the same second.
RE_STAMP_FIELD_RE = re.compile(
    r"^\s*re\s*=\s*(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z)\s*$"
)

# Citation fields by which a NEW ruling declares itself a continuation of an
# open one rather than a competitor. Live vocabulary; refusing these would
# refuse the correct behaviour and leave the incorrect one no harder.
CONTINUATION_FIELD_RE = re.compile(
    r"^\s*(amends|extends|supersedes)\s*=", re.IGNORECASE
)


@dataclass(frozen=True)
class Ruling:
    """One RULING row, resolved to everything the guard needs to name it."""

    line_number: int  # 1-indexed, as a citation writes it
    stamp: str
    lane: str
    subjects: frozenset[str]
    text: str

    @property
    def moment(self) -> datetime | None:
        return parse_stamp(self.stamp)


def parse_stamp(value: str) -> datetime | None:
    """Parse a ledger timestamp. Accepts the seconds and minutes-only shapes
    that both appear in the live file."""
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%MZ"):
        try:
            return datetime.strptime(value, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _fields(line: str) -> list[str]:
    return line.split("|")


def row_stamp(line: str) -> str | None:
    match = STAMP_RE.match(line)
    return match.group(1) if match else None


def row_class(line: str) -> str | None:
    """The row's declared class: the second pipe-field of a stamped row.

    Returns None for anything that is not a stamped, classed row -- headings,
    prose, blank lines, and rows whose second field is free text.
    """
    if row_stamp(line) is None:
        return None
    fields = _fields(line)
    if len(fields) < 2:
        return None
    candidate = fields[1].strip().upper()
    return candidate if candidate in ROW_CLASSES else None


def row_lane(line: str) -> str:
    for field in _fields(line):
        if LANE_FIELD_RE.match(field):
            return field.split("=", 1)[1].strip()
    return ""


def ruling_subjects(line: str) -> frozenset[str]:
    """The ticket ids a RULING row rules ON.

    Read from the row's declared `ticket=` / `tickets=` field. When a row has no
    such field -- a live shape, e.g. `| RULING | lane=orchestrator | OMN-18164
    tfvars pin (...)` -- the first field after `lane=` is the subject field.

    Pointer fields (`extends=`, `consent=`, `related=` ...) and free body prose
    are never the subject. A row naming no ticket in either place has no ticket
    subject: host-scoped and operator-instruction rulings are real and are not
    gated, which is a stated limit rather than an oversight.
    """
    if row_class(line) != "RULING":
        return frozenset()
    fields = _fields(line)

    declared: set[str] = set()
    for field in fields:
        if SUBJECT_FIELD_RE.match(field):
            declared.update(TICKET_RE.findall(field))
    if declared:
        return frozenset(declared)

    lane_index: int | None = None
    for index, field in enumerate(fields):
        if LANE_FIELD_RE.match(field):
            lane_index = index
            break
    if lane_index is None or lane_index + 1 >= len(fields):
        return frozenset()
    candidate = fields[lane_index + 1]
    if POINTER_FIELD_RE.match(candidate):
        return frozenset()
    leading = BARE_SUBJECT_RE.match(candidate)
    if leading is None:
        return frozenset()
    # only the leading run of ids, not every id later in the same prose
    head = candidate[: leading.end()]
    return frozenset(TICKET_RE.findall(head))


def _citations(
    line: str, field_re: re.Pattern[str], ledger_name: str
) -> tuple[frozenset[int], frozenset[str]]:
    lines: set[int] = set()
    stamps: set[str] = set()
    base = Path(ledger_name).name
    for field in _fields(line):
        if not field_re.match(field):
            continue
        value = field.split("=", 1)[1]
        for path_text, number in LINE_CITATION_RE.findall(value):
            if path_text == "<ledger>" or Path(path_text).name == base:
                lines.add(int(number))
        stamps.update(STAMP_CITATION_RE.findall(value))
    if field_re is ACK_FIELD_RE:
        for field in _fields(line):
            bare = RE_STAMP_FIELD_RE.match(field)
            if bare:
                stamps.add(bare.group(1))
    return frozenset(lines), frozenset(stamps)


def continuation_targets(
    line: str, ledger_name: str
) -> tuple[frozenset[int], frozenset[str]]:
    """Rows this row declares itself a continuation of (`amends=`/`extends=`/
    `supersedes=`), by line and by timestamp."""
    return _citations(line, CONTINUATION_FIELD_RE, ledger_name)


def all_rulings(text: str) -> list[Ruling]:
    """Every RULING row in `text`, in file order, with 1-indexed line numbers."""
    rulings: list[Ruling] = []
    for index, line in enumerate(text.splitlines(), start=1):
        if row_class(line) != "RULING":
            continue
        stamp = row_stamp(line)
        if stamp is None:  # unreachable via row_class, kept explicit
            continue
        rulings.append(
            Ruling(
                line_number=index,
                stamp=stamp,
                lane=row_lane(line),
                subjects=ruling_subjects(line),
                text=line,
            )
        )
    return rulings


def _acknowledged(text: str, ledger_name: str) -> tuple[frozenset[int], frozenset[str]]:
    lines: set[int] = set()
    stamps: set[str] = set()
    for line in text.splitlines():
        if row_class(line) is None:
            continue
        cited_lines, cited_stamps = _citations(line, ACK_FIELD_RE, ledger_name)
        lines.update(cited_lines)
        stamps.update(cited_stamps)
    return frozenset(lines), frozenset(stamps)


def open_rulings(
    text: str, ledger_name: str, *, now: datetime | None = None
) -> list[Ruling]:
    """Rulings in `text` that are unacknowledged AND still inside the in-flight
    horizon, and that name at least one ticket subject."""
    acked_lines, acked_stamps = _acknowledged(text, ledger_name)
    cutoff = None
    if now is not None:
        cutoff = now - timedelta(hours=IN_FLIGHT_HORIZON_HOURS)
    open_rows: list[Ruling] = []
    for ruling in all_rulings(text):
        if not ruling.subjects:
            continue
        if ruling.line_number in acked_lines or ruling.stamp in acked_stamps:
            continue
        if cutoff is not None:
            moment = ruling.moment
            if moment is None or moment < cutoff:
                continue
        open_rows.append(ruling)
    return open_rows


def _describe(ruling: Ruling, ledger_name: str) -> str:
    subjects = ", ".join(sorted(ruling.subjects))
    lane = ruling.lane or "unnamed lane"
    return f"{ledger_name}:{ruling.line_number} ({ruling.stamp}, lane={lane}, subject {subjects})"


def _release_path(ruling: Ruling, ledger_name: str) -> str:
    subject = sorted(ruling.subjects)[0]
    return (
        "Release path -- either acknowledge the standing ruling, then rule again:\n"
        f"    <ts> | ACK | from=<your lane> | to={ruling.lane or '<its lane>'} | "
        f"id=<ts>-<your lane> | re={ruling.stamp} | ticket={subject} | <what you did about it>\n"
        "or, if you are continuing that same ruling rather than replacing it, say so "
        f"in the new row: amends={ruling.stamp}"
    )


def refusal_for_payload(payload: str, ledger_text: str, ledger_name: str) -> str | None:
    """The refusal reason for appending `payload` to a ledger whose current
    contents are `ledger_text`, or None when the append is clean.

    Rows inside the payload are checked against the existing file AND against
    each other, in order, so a single append carrying two rulings on one subject
    is refused the same as two separate appends.
    """
    candidate_rulings = [
        (offset, line)
        for offset, line in enumerate(payload.splitlines())
        if row_class(line) == "RULING" and ruling_subjects(line)
    ]
    if not candidate_rulings:
        return None

    working = (
        ledger_text
        if ledger_text.endswith("\n") or not ledger_text
        else ledger_text + "\n"
    )

    for offset, line in candidate_rulings:
        subjects = ruling_subjects(line)
        moment = parse_stamp(row_stamp(line) or "")
        standing = open_rulings(working, ledger_name, now=moment)
        cited_lines, cited_stamps = continuation_targets(line, ledger_name)
        for ruling in standing:
            if not (ruling.subjects & subjects):
                continue
            if ruling.line_number in cited_lines or ruling.stamp in cited_stamps:
                continue  # declared continuation of exactly this ruling
            shared = ", ".join(sorted(ruling.subjects & subjects))
            return (
                f"OMN-18258 ruling guard rejected append -- payload line {offset + 1} is a "
                f"RULING on "
                f"{shared}, which already carries an unacknowledged ruling at "
                f"{_describe(ruling, ledger_name)}. Two rulings in flight on one subject is what "
                "flipped OMN-18209's state three times on 2026-09-12.\n"
                + _release_path(ruling, ledger_name)
            )
        # the payload's own earlier rows are part of the file the next row sees
        working = working + line + "\n"
    return None


__all__: list[str] = [
    "IN_FLIGHT_HORIZON_HOURS",
    "Ruling",
    "open_rulings",
    "refusal_for_payload",
    "ruling_subjects",
]
