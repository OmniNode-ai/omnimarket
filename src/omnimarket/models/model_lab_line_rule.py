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
    lab_nonzero_exit: str  # a regex for an exit code other than zero
    lab_zero_counts: str  # a regex for a count of no failures, removed before a failure is looked for
    lab_failure_trace: (
        str  # a regex; with lab_failed, the words that are a trace of a failure
    )

    def records(self, lines: Sequence[str], at: int) -> str:
        """The Lab line at ``lines[at]`` with the lines that continue it."""
        kept = [lines[at]]
        for line in lines[at + 1 :]:
            if not line.strip() or re.search(self.lab_start, line):
                break
            kept.append(line)
        return "\n".join(kept)

    def passes(self, line: str) -> bool:
        """Whether the Lab line records a pass for what it claims.

        A pass elsewhere on the line never clears a failed clause or an unfinished word. Two kinds of clause are not a
        failure of the claim: one about the base or the state before the change (the red of a red-first proof), and
        one naming the known-bad control, which counts only while a known-good clause on the line carries no failure.
        """
        said = re.sub(self.lab_command, "", line)
        if not re.search(self.lab_pass, said) or re.search(self.lab_unfinished, said):
            return False
        failed = re.compile(self.lab_failed)
        clauses = [c for c in re.split(self.lab_clause_split, said) if c.strip()]
        good_ok = any(
            re.search(self.lab_known_good, c) and not failed.search(c) for c in clauses
        )
        return all(
            not failed.search(c)
            or bool(re.search(self.lab_baseline, c))
            or bool(good_ok and re.search(self.lab_known_bad, c))
            for c in clauses
        )


@lru_cache(maxsize=1)
def load_lab_line_rule() -> ModelLabLineRule:
    return ModelLabLineRule(**json.loads(RULE_FILE.read_text(encoding="utf-8")))


__all__ = ["ModelLabLineRule", "load_lab_line_rule"]
