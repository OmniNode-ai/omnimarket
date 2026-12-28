# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one rule for whether a ``Lab:`` line counts as proof (OMN-26736).

A line counts only when it records a pass and no failure or unfinished word. What a Lab line records runs on over the
lines directly under it, to a blank line or the next Lab line, so a result written under the head counts. The landing decision facts reader and the
landing proof gate both judge a line with it; the patterns are ``lab_line_rule.json`` beside this module.

The same rule says which later commit keeps a line's proof: one that only records an acceptance (OMN-27903).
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
    lab_record_path: str  # a regex a whole changed path matches: a ticket contract
    lab_record_line: str  # a regex a whole changed line matches: an acceptance record

    def record_only(self, patch: str) -> bool:
        """Whether one commit's patch changes nothing but the acceptance record of a ticket contract.

        The patch is ``git diff-tree -p --no-renames --unified=0``. Every changed path is a ticket contract and every
        changed line is an acceptance line. A new, deleted, binary or mode-changed file, or any line this does not
        recognise, answers False.
        """
        changed: list[int] = []  # changed lines counted per file
        in_hunk = False
        for line in patch.removesuffix("\n").split("\n"):
            if line.startswith("diff --git "):
                named = re.fullmatch(r"diff --git a/(.+) b/\1", line)
                if named is None or not re.fullmatch(self.lab_record_path, named[1]):
                    return False
                changed.append(0)
                in_hunk = False
            elif not changed:
                return False
            elif line.startswith("@@"):
                in_hunk = True
            elif in_hunk and line.startswith(("+", "-")):
                if not re.fullmatch(self.lab_record_line, line[1:]):
                    return False
                changed[-1] += 1
            elif not (
                line.startswith("\\")
                if in_hunk
                else line.startswith(("index ", "--- ", "+++ "))
            ):
                return False
        return bool(changed) and all(changed)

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
