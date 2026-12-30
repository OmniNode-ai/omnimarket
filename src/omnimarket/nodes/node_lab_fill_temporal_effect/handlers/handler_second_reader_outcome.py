# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load a pass's second-reader lines and answer what became of every change that asked (OMN-27838).

The plan step's answer is all a finished pass leaves to read, so a change that asked and got no line is named in it
with the reason: held, already answered, already accepted, not a waiting draft, over the limit, unread or refused.
"""

from __future__ import annotations

import sys

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.owed_second_reader_lines import (
    asked,
    second_reader_lines,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderDraft,
    ModelSecondReaderLine,
    ModelSecondReaderOutcome,
    ModelSecondReaderOutcomeRequest,
)


class HandlerSecondReaderOutcome:
    """One pass over the requests: the lines loaded and settled, and why any other change got none."""

    def handle(
        self, request: ModelSecondReaderOutcomeRequest
    ) -> ModelSecondReaderOutcome:
        read = request.read
        held: dict[str, str] = {}
        answered: set[str] = set()
        accepted: set[str] = set()

        def holder(pr: str, asker: str) -> str:
            who = request.held(pr, asker)
            if who:
                held[pr] = who
            return who

        def settled(key: str) -> bool:
            done = request.settled(key)
            if done:
                answered.add(key)
            return done

        def carried(pr: str, ticket: str, head: str) -> bool | None:
            found = request.accepted(pr, ticket, head)
            if found:
                accepted.add(pr)
            return found

        # A dry read counts every waiting head, even when this pass has no places.
        bound = len(read.drafts) if request.dry_run else read.max_lines
        lines: list[ModelSecondReaderLine] = []
        unread: list[str] = []
        for rows in (request.priority_rows, read.rows):
            result = second_reader_lines(
                read.model_copy(update={"rows": rows, "max_lines": bound - len(lines)}),
                request.read_delivers,
                carried,
                held=holder,
                settled=settled,
            )
            lines.extend(result.lines)
            unread.extend(result.unread)
        eligible = len(lines)
        if request.dry_run:
            return ModelSecondReaderOutcome(
                eligible=eligible,
                would_load=min(eligible, read.max_lines),
                unread=tuple(unread),
            )
        text = "".join(f"{line.raw}\n" for line in lines)
        refused = request.load(text) if text else ()
        for each in refused:
            sys.stderr.write(f"lane-queue SECOND-READER-REFUSED {each.reason}\n")
        # A refused line has its own ledger row; it is settled too, so a head is answered once.
        for line in lines:
            request.settle(line.key, line.lane)

        explained = {line.key.partition("@")[0] for line in lines}
        explained |= {why.partition(": ")[0] for why in unread}
        passed_over: list[str] = []
        for pr, (named_head, _, _) in asked(
            (*request.priority_rows, *read.rows), read.phrase
        ).items():
            facts = read.drafts.get(pr, ModelSecondReaderDraft())
            waiting = (
                facts.state.upper() == "OPEN"
                and facts.draft
                and facts.head_sha.startswith(named_head)
            )
            if pr in explained or pr in held:
                continue
            if not waiting:
                passed_over.append(f"{pr}: not an open draft at the named head")
            elif f"{pr}@{facts.head_sha}" in answered:
                passed_over.append(f"{pr}: already answered at head {facts.head_sha}")
            elif pr in accepted:
                passed_over.append(
                    f"{pr}: already carries the acceptance at head {facts.head_sha}"
                )
            else:
                passed_over.append(
                    f"{pr}: over the limit of {read.max_lines} lines a pass"
                )

        not_stored = {each.lane for each in refused}
        return ModelSecondReaderOutcome(
            eligible=eligible,
            would_load=eligible,
            loaded=tuple(x.lane for x in lines if x.lane not in not_stored),
            refused=tuple(f"{each.lane}: {each.reason}" for each in refused),
            held=tuple(f"{pr}: held by {who}" for pr, who in held.items()),
            passed_over=tuple(passed_over),
            unread=tuple(unread),
        )


__all__ = ["HandlerSecondReaderOutcome"]
