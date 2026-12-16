# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator-question resend guard, ported into the reducer's judge (OMN-19609; the rule is OMN-20891).

A question is a MSG to the operator, keyed by ``ledger_row_grammar.question_key_for_row``. It is open from
the first row that asks it until a RULING or OPERATOR-CONSENT row names it (its id, its stamp or its key),
or an ACK answering it (``re=`` its id) cites such a row by stamp. A second question on an open key is
refused. The refusal text and its rule name are the file judge's.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from omnimarket.handlers.ledger_row_grammar import (
    FIELD_RE,
    STAMP,
    Row,
    is_operator_question,
    operator_question_key,
    parse_row,
    question_key_for_row,
)

TICKET = "OMN-20891"
ANSWER_TYPES = frozenset({"RULING", "OPERATOR-CONSENT"})
READ_TYPES = ANSWER_TYPES | {"MSG", "ACK"}
_MARKERS = tuple(f"| {kind} |" for kind in sorted(READ_TYPES))
_STAMP_RE = re.compile(STAMP)
_TOKEN_SPLIT_RE = re.compile(r"[\s|,;()\"'`]+")
NOT_A_REFERENCE_KEYS = frozenset({"unrelated"})


def _references(row: Row) -> str:
    """The row's cells after its stamp and type, without the cells that disclaim a row."""
    return " | ".join(
        cell
        for cell in row.cells
        if not (
            (match := FIELD_RE.match(cell))
            and match.group("key").lower() in NOT_A_REFERENCE_KEYS
        )
    )


@dataclass
class _Open:
    key: str
    question_id: str
    stamp: str
    sender: str
    times: int = 1


@dataclass
class OpenQuestions:
    """The fold: open questions by key, and every reference (id or stamp) that names one."""

    open: dict[str, _Open] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    answer_stamps: set[str] = field(default_factory=set)

    def fold_text(self, text: str) -> None:
        for line in text.splitlines():
            if any(marker in line for marker in _MARKERS):
                row = parse_row(line, types=READ_TYPES)
                if row is not None:
                    self.fold(row)

    def fold(self, row: Row) -> None:
        if is_operator_question(row):
            self._ask(row)
        elif row.row_type in ANSWER_TYPES:
            self.answer_stamps.add(row.stamp)
            self._answer(row)
        elif row.row_type == "ACK":
            self._ack(row)

    def open_for(self, row: Row) -> _Open | None:
        """The open question ``row`` would re-ask, or None when its key is not open."""
        return self.open.get(question_key_for_row(row))

    def _ask(self, row: Row) -> None:
        key = question_key_for_row(row)
        question_id = row.token("id") or row.stamp
        self.refs[question_id] = key
        self.refs.setdefault(row.stamp, key)
        if key in self.open:
            self.open[key].times += 1
            return
        sender = row.token("from") or row.token("lane") or "unknown"
        self.open[key] = _Open(key, question_id, row.stamp, sender)

    def _answer(self, row: Row) -> None:
        rest = _references(row)
        tokens = {
            token.rstrip(".:")
            for token in _TOKEN_SPLIT_RE.split(rest.casefold())
            if token
        }
        named = {key for ref, key in self.refs.items() if ref in rest}
        named |= {
            key for key in self.open if not key.startswith("text:") and key in tokens
        }
        named |= {operator_question_key(value) for value in row.fields.get("qkey", [])}
        for key in named:
            self.open.pop(key, None)

    def _ack(self, row: Row) -> None:
        answered = row.token("re")
        key = self.refs.get(answered or "")
        if key is None or key not in self.open:
            return
        cited = set(_STAMP_RE.findall(_references(row))) - {answered, row.stamp}
        if cited & self.answer_stamps:
            self.open.pop(key, None)


def refusal_for_payload(payload: str, history: str, ledger_name: str) -> str | None:
    """The refusal for a payload that asks the operator a question still open, or None.

    ``history`` is the question history the caller reads (the MSG, ACK, RULING and OPERATOR-CONSENT
    rows before the payload); the payload's own earlier rows count as well."""
    rows = [parse_row(line) for line in payload.splitlines()]
    if not any(row is not None and is_operator_question(row) for row in rows):
        return None
    fold = OpenQuestions()
    fold.fold_text(history)
    for number, row in enumerate(rows, start=1):
        if row is None:
            continue
        if is_operator_question(row):
            entry = fold.open_for(row)
            if entry is not None:
                return (
                    f"{TICKET} operator question rejected append to {ledger_name} -- line "
                    f"{number}: key={entry.key} is already open as id={entry.question_id} "
                    f"(asked {entry.stamp} by {entry.sender}, {entry.times} time(s)); a question "
                    "still open is never re-sent. Read the open questions with `onex-ledger "
                    "open-questions`; one closes when a RULING or OPERATOR-CONSENT row names its "
                    "id or key. Nothing was written."
                )
        fold.fold(row)
    return None


__all__: list[str] = ["READ_TYPES", "OpenQuestions", "refusal_for_payload"]
