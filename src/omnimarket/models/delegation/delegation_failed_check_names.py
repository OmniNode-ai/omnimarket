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


def failed_check_names(
    *,
    rule_evaluations: Iterable[ModelQualityRuleEvaluation] = (),
    check_names: Iterable[str] = (),
    failure_reasons: Iterable[str] = (),
) -> tuple[str, ...]:
    """Return the failed check names in order, without repeats.

    Failed rule evaluations and recorded check names come first. A gate
    decision that names neither is named by its reason categories.
    """
    named = [
        *(evaluation.rule for evaluation in rule_evaluations if not evaluation.passed),
        *check_names,
    ]
    names = [name for name in named if _CHECK_NAME_RE.fullmatch(name)]
    if not named:
        names = [
            match.group(1)
            for reason in failure_reasons
            if (match := _REASON_CATEGORY_RE.match(reason))
        ]
    return tuple(dict.fromkeys(names))


__all__ = ["failed_check_names"]
