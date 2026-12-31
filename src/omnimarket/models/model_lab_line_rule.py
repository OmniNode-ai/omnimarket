# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one rule for whether a ``Lab:`` line counts as proof (OMN-26736).

A line counts only when it records a pass and no failure or unfinished word. What a Lab line records runs on over the
lines directly under it, to a blank line or the next Lab line, so a result written under the head counts. The landing decision facts reader and the
landing proof gate both judge a line with it; the patterns are ``lab_line_rule.json`` beside this module.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict

RULE_FILE = Path(__file__).resolve().parent / "lab_line_rule.json"


class ModelLabLineRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lab_start: str  # a regex; a line that matches opens a Lab line
    lab_pass: str  # a regex; a line with no match records no pass
    lab_failed: str  # a regex; a clause that matches records a refused or failed run, or a result that is not proven
    lab_unfinished: str  # a regex; a line that matches records a run that has not finished or passed yet
    lab_command: str  # a regex for the quoted command, whose own words are not a result
    lab_clause_split: str  # a regex splitting a Lab line into clauses
    lab_known_bad: str  # a regex; a failed clause naming the known-bad control is its refusal, not a failure
    lab_known_good: str  # a regex; the known-bad exemption holds only while a clause naming this records no failure
    lab_baseline: (
        str  # a regex; a failed clause about the base or the state before the change
    )
    # OMN-28654: the second check, on the head's own words. It is the landing proof gate handler's
    # ``load_head_lab_line_rule``, and it can only take a pass away.
    lab_head_failed: (
        str  # a regex; lab_failed with every nonzero exit spelling and collection ERROR
    )
    lab_result_words: (
        str  # a regex for the words that state a result and name no subject
    )
    lab_filler_words: str  # a regex for the words a bare result part may also hold
    lab_part_split: str  # a regex cutting a clause into parts at its joining words
    lab_given_name: (
        str  # a regex; group 1 is head or base, group 2 the name the line gives for it
    )
    lab_before_change: str  # a regex for the phrases with "before" that mark the base
    lab_before_side: str  # a regex for counts said with a bare "before"; it marks the base only beside a bare "after"
    lab_after_side: str  # a regex for another part's counts said with a bare "after", which then decide
    lab_head_mark: str  # a regex; a part that matches speaks of the head
    lab_base_mark: str  # a regex; a part that matches speaks of the base
    lab_trailing_base: (
        str  # a regex for a base phrase that the parts before it may take over
    )
    # OMN-28654: two failures the second check reads, clause by clause, like a failure said about the head.
    lab_denied_pass: (
        str  # a regex for a pass word that a denial in the same part governs
    )
    lab_head_code: (
        str  # a regex for a result code other than zero, however it is spelled
    )
    # OMN-28654: the ``head=<sha>`` cell that opens a line names what the whole line is about, not one clause.
    lab_head_cell: (
        str  # a regex for that cell, matched on the text behind ``lab_start``
    )
    lab_overlaid_base: str  # a regex for the base run with the head's files laid over it; group 1 names the base

    def records(self, lines: Sequence[str], at: int) -> str:
        """The Lab line at ``lines[at]`` with the lines that continue it."""
        kept = [lines[at]]
        for line in lines[at + 1 :]:
            if not line.strip() or re.search(self.lab_start, line):
                break
            kept.append(line)
        return "\n".join(kept)

    def passes(self, line: str) -> bool:
        """Whether the Lab line records a pass for what it claims."""
        return self.refusing_clause(line) is None

    def refusing_clause(self, line: str) -> str | None:
        """The clause that keeps the line from recording a pass; None when it passes, "" when it states no pass.

        A pass elsewhere on the line never clears a failed clause or an unfinished word. Two kinds of clause are not a
        failure of the claim: one about the base or the state before the change (the red of a red-first proof), and
        one naming the known-bad control, which counts only while a known-good clause on the line carries no failure.
        """
        said = re.sub(self.lab_command, "", line)
        clauses = [c for c in re.split(self.lab_clause_split, said) if c.strip()]
        if re.search(self.lab_unfinished, said):
            return next((c for c in clauses if re.search(self.lab_unfinished, c)), "")
        if not re.search(self.lab_pass, said):
            return ""
        failed = re.compile(self.lab_failed)
        good_ok = any(
            re.search(self.lab_known_good, c) and not failed.search(c) for c in clauses
        )
        return next(
            (
                c
                for c in clauses
                if failed.search(c)
                and not re.search(self.lab_baseline, c)
                and not (good_ok and re.search(self.lab_known_bad, c))
            ),
            None,
        )


@lru_cache(maxsize=1)
def load_lab_line_rule() -> ModelLabLineRule:
    return ModelLabLineRule(**json.loads(RULE_FILE.read_text(encoding="utf-8")))


__all__ = ["ModelLabLineRule", "load_lab_line_rule"]
