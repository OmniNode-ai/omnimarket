# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

# Copyright (c) 2026 OmniNode Team
"""Cause and claim grounding checks of the delegation quality gate.

``causes_grounded`` (OMN-26777) refuses an answer that states a cause the input
does not hold. ``claims_grounded`` (OMN-19199) moved here unchanged from the
gate handler, whose file may only shrink (canonical-file-shape ratchet).
Both read their declaration from the gate node's ``contract.yaml``.
"""

from __future__ import annotations

import re
from functools import lru_cache

from omnimarket.delegation.content_grounding import (
    _contract_section,
    evaluate_claim_grounding,
    resolve_claim_grounding_policy,
)
from omnimarket.delegation.identifier_grounding import (
    answer_segment,
    resolve_identifier_grounding_policy,
)
from omnimarket.handlers.task_context import StatedPrompt
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_cause_grounding import (
    ModelCauseGroundingPolicy,
    ModelCauseGroundingVerdict,
    ModelUngroundedCause,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_identifier_grounding import (
    ModelUngroundedIdentifier,
)

UNGROUNDED_PREFIX = "UNGROUNDED"

_CAUSE_SECTION = "cause_grounding"
_MARKUP_RE = re.compile(r"[*_`]+")


@lru_cache(maxsize=64)
def compiled(pattern: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(pattern, flags)


@lru_cache(maxsize=1)
def resolve_cause_grounding_policy() -> ModelCauseGroundingPolicy:
    """Load the contract's ``cause_grounding`` block. Fail-closed."""
    return ModelCauseGroundingPolicy.model_validate(_contract_section(_CAUSE_SECTION))


_WORD_RE = re.compile(r"[a-z][a-z0-9]*")


def _cause_stems(text: str, policy: ModelCauseGroundingPolicy) -> list[str]:
    """The content words of ``text``, each cut to its declared stem length."""
    stop = set(policy.stop_words)
    return [
        word[: policy.stem_length]
        for word in _WORD_RE.findall(text.lower())
        if len(word) >= policy.min_word_length and word not in stop
    ]


def evaluate_cause_grounding(
    *,
    content: str,
    grounding_source: str | None,
    policy: ModelCauseGroundingPolicy,
) -> ModelCauseGroundingVerdict:
    """Check every cause the answer states against the source.

    OMN-26777. Identifier, number and claim grounding all anchor on a token the
    answer repeats from the input. A cause is a sentence about no identifier at
    all ("it is a theme setting"), so none of them sees an invented one. Each
    cause the answer states ("because ...", "due to ...", "probably ...") must
    be taken from the input: at least the declared share of its content words
    must occur in the source. A statement that discloses the cause is not known
    or not given, or marks it unverified, states no cause and is not held to
    this. ``None`` -- a gate input with no source -- and an input that does not
    ask for a cause yield an unevaluated verdict, recorded by the caller as
    skipped, never as a pass.
    """
    if grounding_source is None or not any(
        compiled(pattern, re.IGNORECASE).search(grounding_source)
        for pattern in policy.applies_when_source_matches
    ):
        return ModelCauseGroundingVerdict(evaluated=False)

    terminator = (
        resolve_identifier_grounding_policy().answer_segment.stray_trace_terminator
    )
    answer = answer_segment(content, terminator=terminator)
    for pattern in policy.excluded_answer_spans:
        answer = compiled(pattern, re.DOTALL).sub(" ", answer)
    answer = _MARKUP_RE.sub("", answer)
    source_stems = set(_cause_stems(grounding_source, policy))
    checked = 0
    ungrounded: list[ModelUngroundedCause] = []
    seen: set[str] = set()
    for statement in compiled(policy.statement_split, re.IGNORECASE).split(answer):
        if not statement or not statement.strip():
            continue
        if any(
            compiled(marker, re.IGNORECASE).search(statement)
            for marker in policy.disclosure_markers
        ):
            continue
        for pattern in policy.cause_patterns:
            for match in compiled(pattern, re.IGNORECASE).finditer(statement):
                cause = match.group("cause").strip()
                stems = _cause_stems(cause, policy)
                if not stems:
                    continue
                checked += 1
                held = sum(1 for stem in stems if stem in source_stems)
                if held / len(stems) >= policy.min_grounded_fraction:
                    continue
                key = cause.lower()
                if key in seen:
                    continue
                seen.add(key)
                ungrounded.append(
                    ModelUngroundedCause(
                        cause=cause,
                        grounded_words=held,
                        content_words=len(stems),
                        statement=statement.strip()[:200],
                    )
                )

    return ModelCauseGroundingVerdict(
        evaluated=True,
        checked_count=checked,
        ungrounded=tuple(ungrounded[: policy.failure_policy.max_reported]),
    )


def cause_grounding_check_name() -> str:
    """The contract-declared DoD name that arms the cause-grounding check."""
    return resolve_cause_grounding_policy().check_name


def check_causes_grounded(
    content: str,
    grounding_source: str | None,
) -> tuple[str | None, bool, tuple[ModelUngroundedIdentifier, ...]]:
    """Run the contract-declared cause-grounding check (OMN-26777).

    Returns ``(failure_reason_or_None, evaluated, ungrounded)``. Each cause the
    source does not hold is carried as a ``ModelUngroundedIdentifier`` row of
    class ``cause``, rendered ``cause:a theme setting (0 of 2 words ...)``.
    """
    verdict = evaluate_cause_grounding(
        content=content,
        grounding_source=grounding_source,
        policy=resolve_cause_grounding_policy(),
    )
    if not verdict.evaluated:
        return None, False, ()
    rows = tuple(
        ModelUngroundedIdentifier(
            class_name="cause",
            identifier=item.rendered(),
            looked_up_as=item.cause,
        )
        for item in verdict.ungrounded
    )
    if not rows:
        return None, True, ()
    rendered = "; ".join(item.rendered() for item in verdict.ungrounded)
    reason = (
        f"{UNGROUNDED_PREFIX}: {len(rows)} cause(s) stated by the response "
        f"are not taken from the input and are not marked unknown or "
        f"unverified: {rendered}"
    )
    return reason, True, rows


def check_claims_grounded(
    content: str,
    grounding_source: str | None,
) -> tuple[str | None, bool, tuple[ModelUngroundedIdentifier, ...]]:
    """Run the contract-declared claim-grounding check (OMN-19199).

    Returns ``(failure_reason_or_None, evaluated, ungrounded)``. Each state the
    source does not support is carried as a ``ModelUngroundedIdentifier`` row of
    class ``claim``, rendered ``claim:deprioritized (OMN-19174)``.
    """
    verdict = evaluate_claim_grounding(
        content=content,
        grounding_source=grounding_source,
        policy=resolve_claim_grounding_policy(),
        state_claim_source=grounding_source.state_claim_source
        if isinstance(grounding_source, StatedPrompt)
        else None,
    )
    if not verdict.evaluated:
        return None, False, ()
    rows = tuple(
        ModelUngroundedIdentifier(
            class_name="claim",
            identifier=item.rendered(),
            looked_up_as=item.term,
        )
        for item in verdict.ungrounded
    )
    if not rows:
        return None, True, ()
    rendered = ", ".join(
        f'{item.rendered()} in "{item.clause[:80]}"' for item in verdict.ungrounded
    )
    reason = (
        f"{UNGROUNDED_PREFIX}: {len(rows)} state(s) asserted by the response "
        f"occur nowhere in the source rows of the thing they are about: {rendered}"
    )
    return reason, True, rows
