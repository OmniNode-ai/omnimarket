# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Planted faults: copies of the reducer with one rule broken.

A source fault is made from the handler's own source text, inside one named
function, and loaded as a module of its own; a text that is no longer there
fails the load instead of planting nothing. An output fault changes the answer
of the unchanged handler, so it plants the same fault whatever the handler's
text is. Every fault names the bounds its history is searched in.
"""

from __future__ import annotations

import inspect
import types
from dataclasses import dataclass
from typing import Any

from omnimarket.nodes.node_placer_row_reducer.handlers import (
    handler_placer_row_reducer as product,
)
from omnimarket.nodes.node_placer_row_reducer.models.model_placer_row import (
    EventKind,
    ModelPlacerRowDecision,
    ModelPlacerRowRequest,
    Reason,
    Verdict,
)
from tests.nodes.node_placer_row_reducer import queue_judge as judge
from tests.nodes.node_placer_row_reducer import queue_world as qw

PLAIN = qw.Bounds(max_mom=1)
# one send delivered as a second, separate request
DOUBLED = qw.Bounds(max_mom=1, dups=True)
# the reopen that follows an audited exit is left out: the reducer's own fault there
# would be the first thing every planted copy shows
AUDIT = qw.Bounds(
    audit=True, verdicts=True, deaths=True, max_mom=1, no_reopen_after_exit=True
)
AUDIT_ALL = qw.Bounds(audit=True, verdicts=True, deaths=True, max_mom=1)
RETRY = qw.Bounds(max_att=2, max_mom=2)


@dataclass(frozen=True)
class Planted:
    name: str
    bounds: qw.Bounds
    catches: tuple[str, ...]  # any of these judged faults counts as caught
    function: str = ""
    old: str = ""
    new: str = ""
    keeps_number: bool = False


class KeepsNumber:
    """The reducer with one fault put on its answer: a reopen keeps the number."""

    def handle(self, request: ModelPlacerRowRequest) -> ModelPlacerRowDecision:
        answer = product.HandlerPlacerRowReducer().handle(request)
        event = request.event
        if (
            event.kind is EventKind.VERDICT
            and event.verdict is Verdict.REOPEN
            and answer.reason is Reason.APPLIED
        ):
            row = answer.row.model_copy(update={"attempt": request.row.attempt})
            return answer.model_copy(update={"row": row})
        return answer


def mutated_source(function: str, old: str, new: str) -> str:
    source = inspect.getsource(product)
    start = source.index(f"\ndef {function}(")
    end = source.find("\ndef ", start + 5)
    end = len(source) if end < 0 else end
    body = source[start:end]
    if body.count(old) != 1:
        raise ValueError(f"{function}: the text to replace is there {body.count(old)}x")
    return source[:start] + body.replace(old, new) + source[end:]


def load(fault: Planted) -> Any:
    """The reducer that carries the fault; its ``planted_source`` shows it loaded."""
    if fault.keeps_number:
        return KeepsNumber()
    source = mutated_source(fault.function, fault.old, fault.new)
    module = types.ModuleType(f"planted_placer_row_{fault.name}")
    exec(compile(source, module.__name__, "exec"), module.__dict__)
    reducer = module.__dict__["HandlerPlacerRowReducer"]()
    reducer.planted_source = source
    return reducer


FAULTS: tuple[Planted, ...] = (
    Planted(
        "reopen_keeps_attempt_number",
        AUDIT_ALL,
        (judge.STARTED_TWICE_ATTEMPT,),
        keeps_number=True,
    ),
    Planted(
        "consume_twice",
        DOUBLED,
        (judge.APPROVED_ON_CONSUMED,),
        "on_consume_asked",
        "    if row.consumed:\n        return",
        "    if False:\n        return",
    ),
    Planted(
        "receipt_of_older_grant_settles",
        RETRY,
        (judge.LATE_CHANGED, judge.UNRESOLVED_DROPPED),
        "on_receipt_read",
        "    if run_numbers_differ(row, a, run):\n"
        "        return PlacerStep(row=row, reason=Reason.STALE)\n"
        "    if run_names_differ(row, a, run):\n"
        "        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)\n",
        "",
    ),
    Planted(
        "doubled_answer_counted_twice",
        qw.Bounds(max_att=3, max_mom=1),
        (judge.LATE_CHANGED,),
        "on_receipt_read",
        "    if a is None:\n        return PlacerStep(row=row, reason=Reason.NO_MARK)\n",
        "    if a is None:\n"
        "        if outcome is Outcome.FAILED and row.attempt < row.attempts_allowed:\n"
        "            again = row.model_copy(update={'attempt': row.attempt + 1})\n"
        "            return PlacerStep(row=again, reason=Reason.APPLIED)\n"
        "        return PlacerStep(row=row, reason=Reason.NO_MARK)\n",
    ),
    Planted(
        "lost_answer_treated_as_not_started",
        PLAIN,
        (judge.UNRESOLVED_DROPPED,),
        "on_read_absent",
        "    if not row.consumed:\n",
        "    if row.consumed:\n"
        "        dropped = drop_mark(row).model_copy(update={'phase': Phase.IN_REVIEW})\n"
        "        return PlacerStep(row=dropped, reason=Reason.APPLIED)\n"
        "    if not row.consumed:\n",
    ),
    Planted(
        "never_emits_a_start",
        PLAIN,
        (judge.NEVER_STARTED,),
        "on_consume_asked",
        "    if lease is LeaseAnswer.ENDED:\n",
        "    if True:\n",
    ),
    Planted(
        "applied_answer_with_line_unchanged",
        DOUBLED,
        (qw.BAD_APPROVAL_UNCHANGED,),
        "on_consume_asked",
        "reason=Reason.ALREADY_CONSUMED",
        "reason=Reason.APPLIED",
    ),
    Planted(
        "write_intent_wrong_version",
        PLAIN,
        (qw.BAD_WRITE,),
        "intents_for",
        "                row_version=row_version,\n",
        "                row_version=row_version + '-other',\n",
    ),
    Planted(
        "write_intent_wrong_accepted_revision",
        PLAIN,
        (qw.BAD_WRITE,),
        "intents_for",
        "                accepted_number=row.accepted.number,\n",
        "                accepted_number=row.accepted.number + 1,\n",
    ),
    Planted(
        "foreign_assignment_digest_accepted",
        qw.Bounds(max_mom=1, foreign=True),
        (qw.BAD_IDENTITY,),
        "run_names_differ",
        "or (run.assignment_digest != assignment.assignment_digest)",
        "or False",
    ),
    Planted(
        "foreign_lease_generation_accepted",
        qw.Bounds(max_mom=1, foreign=True),
        (qw.BAD_IDENTITY,),
        "on_consume_asked",
        "        run_numbers_differ(row, a, run)\n"
        "        or run.revision != row.accepted.number\n"
        "        or run.lease_number != row.lease_number\n",
        "        run_numbers_differ(\n"
        "            row, a, run.model_copy(update={'lease_number': a.lease_number})\n"
        "        )\n"
        "        or run.revision != row.accepted.number\n",
    ),
    Planted(
        "consume_after_lease_end",
        PLAIN,
        (qw.BAD_APPROVAL_LEASE,),
        "on_consume_asked",
        "    if lease is LeaseAnswer.ENDED:\n",
        "    if False:\n",
    ),
    Planted(
        "missing_revoke_intent",
        PLAIN,
        (judge.NEVER_STARTED,),
        "intents_for",
        "    if event.kind is EventKind.REVOCATION_DUE and",
        "    if False and",
    ),
    Planted(
        "revoke_intent_names_another_grant",
        PLAIN,
        (judge.NEVER_STARTED,),
        "intents_for",
        "            PlacerIntent(kind=IntentKind.REVOKE_SLOT, "
        "grant_id=row.assignment.grant_id)\n",
        "            PlacerIntent(kind=IntentKind.REVOKE_SLOT, grant_id='g9')\n",
    ),
    Planted(
        "receipt_needs_both_lease_generations_equal",
        PLAIN,
        (qw.NEVER_SETTLED,),
        "on_receipt_read",
        "    if lease is LeaseAnswer.ENDED:\n",
        "    if a.lease_number != row.lease_number:\n"
        "        return PlacerStep(row=row, reason=Reason.STALE)\n"
        "    if lease is LeaseAnswer.ENDED:\n",
    ),
    Planted(
        "refusal_counts_an_attempt",
        PLAIN,
        (judge.RETRY_PAST_LIMIT,),
        "on_receipt_read",
        "    else:\n        new_row = drop_mark(row)\n",
        "    else:\n"
        "        new_row = drop_mark(row).model_copy(\n"
        "            update={'attempt': row.attempt + 1}\n"
        "        )\n",
    ),
    Planted(
        "refusal_leaves_the_grant_usable",
        DOUBLED,
        (judge.APPROVED_TWICE,),
        "on_receipt_read",
        "    else:\n        new_row = drop_mark(row)\n",
        "    else:\n        new_row = row.model_copy(update={'consumed': False})\n",
    ),
    Planted(
        "stale_audit_reading_accepted",
        qw.Bounds(audit=True, deaths=True, max_att=2, max_mom=1, lapses=False),
        (judge.UNRESOLVED_DROPPED, judge.NEXT_WHILE_LIVE),
        "on_audited_exit",
        "    if run_numbers_differ(row, a, run):\n"
        "        return PlacerStep(row=row, reason=Reason.STALE)\n"
        "    if run_names_differ(row, a, run):\n"
        "        return PlacerStep(row=row, reason=Reason.WRONG_IDENTITY)\n",
        "",
    ),
    Planted(
        "same_text_compared_by_digest_alone",
        qw.Bounds(edits=True, max_edit=2, max_mom=1, lapses=False),
        (judge.OLD_TEXT_STARTED,),
        "on_consume_asked",
        "        or run.revision != row.accepted.number\n",
        "",
    ),
)
