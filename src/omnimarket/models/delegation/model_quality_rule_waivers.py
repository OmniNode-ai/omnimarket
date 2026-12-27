# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The prompts that waive a declared quality rule (OMN-19432, OMN-20844)."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModelQualityRuleWaivers(BaseModel):
    """What a request's own words and material say about whether a rule applies."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    waived_when_prompt_matches: tuple[str, ...] = Field(
        default=(),
        description=(
            "Case-insensitive `re` patterns for prompts whose OWN output layout "
            'contradicts this rule (OMN-19432). A prompt that says "one line per '
            'item" or "answer only JSON" cannot also be asked for numbered '
            "steps or line citations: the model obeyed the task and the gate "
            "refused the obedience, or obeyed the injected directive and the "
            "task's own format failed. A match removes the rule from the "
            "request's HEURISTIC band, so the directive is neither stated to the "
            "model nor enforced by the gate. The deterministic floor is never "
            "waived by a prompt."
        ),
    )

    waived_unless_prompt_matches: tuple[str, ...] = Field(
        default=(),
        description=(
            "Case-insensitive, multi-line `re` patterns for the input this rule "
            "judges (OMN-20844). The rule applies only when the prompt matches at "
            "least one; a prompt that matches none carries nothing for the rule to "
            "be about, and the rule leaves the request's HEURISTIC band exactly as "
            "a `waived_when_prompt_matches` match does. `cites_specific_lines` "
            "declares what a numbered line looks like: a workflow-selection task "
            "has no lines to cite, and a rule that demands them refuses the "
            "correct answer while its directive tells the model to invent a "
            "citation. Empty means the rule needs no such input. A prompt that "
            "is not given (None) never waives."
        ),
    )

    waived_unless_material_matches: tuple[str, ...] = Field(
        default=(),
        description=(
            "Case-insensitive, multi-line `re` patterns for evidence handed over "
            "with the request (OMN-19432). Read after "
            "`waived_unless_prompt_matches`: the rule applies only when the "
            "prompt also carries such material, or material is attached beside "
            "it. The prompt side and the gate decide this with one function, "
            "`carries_material`. Empty means the rule needs none."
        ),
    )

    @field_validator(
        "waived_when_prompt_matches",
        "waived_unless_prompt_matches",
        "waived_unless_material_matches",
    )
    @classmethod
    def _waiver_patterns_compile(cls, patterns: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(
                    f"waiver pattern {pattern!r} is not a valid regular "
                    f"expression: {exc}"
                ) from exc
        return patterns
