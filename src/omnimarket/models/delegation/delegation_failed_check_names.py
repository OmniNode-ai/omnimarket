# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name the quality checks a delegation failed, without any answer text."""

import re
from collections.abc import Iterable

from omnimarket.models.delegation.wire.model_quality_gate import (
    ModelQualityRuleEvaluation,
)

# A rule name can come from a caller's acceptance criteria, so only an
# identifier-shaped one is recorded; free text is left out.
_CHECK_NAME_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,79}")
# A failure reason starts with a fixed category code. Only that code is kept:
# the rest of the reason can quote the answer.
_REASON_CATEGORY_RE = re.compile(r"([A-Z]+(?:_[A-Z]+)*):")
# The orchestrator's own reason for a floor that failed twice names its rules at the end; a reason of another kind can
# quote the answer, so rule names are read from this one only.
_REPEATED_FLOOR_RULES_RE = re.compile(
    r"repeated_deterministic_floor: .*; failed_rules=([A-Za-z0-9_.,-]+)"
)
# Its reason for a refused answer opens with one of these labels and may list the blocking rules. The text after the
# failures marker can quote the answer, so nothing past it is read.
_GIVE_BACK_LABEL_RE = re.compile(
    r"(?:rubric_failed|pre_filter_rejected|score_below_required_bar|acceptance_criteria_failed): "
)
# The class scorer refuses an answer the gate passed with one whole entry per criterion. An entry with more than a name
# after the label is the orchestrator's sentence above, or text that is no name.
_SCORER_CRITERION_RE = re.compile(rf"rubric_failed: ({_CHECK_NAME_RE.pattern})")
_FAILURES_MARKER = "; failures="
_DECIDING_RULES_MARKER = " deciding_rules="


def _listed_rules(reason: str) -> list[str]:
    """Return the rule names the orchestrator's own reason lists, if it is one."""
    if floor := _REPEATED_FLOOR_RULES_RE.fullmatch(reason):
        return floor.group(1).split(",")
    if _GIVE_BACK_LABEL_RE.match(reason):
        own_part = reason.split(_FAILURES_MARKER, 1)[0]
        _, marker, rules = own_part.partition(_DECIDING_RULES_MARKER)
        if marker:
            return rules.split(",")
    return []


def failed_check_names(
    *,
    rule_evaluations: Iterable[ModelQualityRuleEvaluation] = (),
    check_names: Iterable[str] = (),
    failure_reasons: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return the failed check names in order, without repeats.

    Failed rule evaluations and recorded check names come first. A gate
    decision that names neither is named by its reason categories, or by the rules the orchestrator's reason lists.
    The criteria the class scorer refused are named either way: a failed rule that only scores did not decide.
    """
    named = [
        *(evaluation.rule for evaluation in rule_evaluations if not evaluation.passed),
        *check_names,
    ]
    names = [name for name in named if _CHECK_NAME_RE.fullmatch(name)]
    for reason in failure_reasons:
        if criterion := _SCORER_CRITERION_RE.fullmatch(reason):
            names.append(criterion.group(1))
        elif not named:
            if rules := _listed_rules(reason):
                names.extend(rule for rule in rules if _CHECK_NAME_RE.fullmatch(rule))
            elif match := _REASON_CATEGORY_RE.match(reason):
                names.append(match.group(1))
    return tuple(dict.fromkeys(names))


__all__ = ["failed_check_names"]
