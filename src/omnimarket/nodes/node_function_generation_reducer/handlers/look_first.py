# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rule a run passes before any code: what each part reuses, composes, extends or writes new (OMN-28527).

Whether a used function is present is not decided here: the import test runs each use's import line before the
first model call.
"""

from __future__ import annotations

from omnimarket.models.function_generation import ModelGenerationContract
from omnimarket.models.function_generation.model_contract import ModelPartSpec
from omnimarket.models.function_generation.model_look_first import (
    EnumPartDecision,
    EnumSearchState,
    ModelSearchReceipt,
    ModelUse,
)


def receipt_difference(
    receipt: ModelSearchReceipt, stored: ModelSearchReceipt
) -> str | None:
    """Return the name of the first differing field between two receipts, or None if they are equal."""
    fields = [
        "part",
        "part_digest",
        "repository",
        "commit",
        "list_digest",
        "scope",
        "policy_version",
        "k",
        "state",
        "candidates",
        "unreadable",
    ]
    for field in fields:
        if getattr(receipt, field) != getattr(stored, field):
            return field
    return None


def _receipt_refusal(
    part: ModelPartSpec, stored: tuple[ModelSearchReceipt, ...]
) -> str | None:
    """Why the part's receipt is not the stored output of a whole search for this part."""
    lf = part.look_first
    if lf is None:
        return "no decision"
    receipt = lf.receipt
    if receipt is None:
        return "no search receipt"
    if receipt.part != part.name:
        return f"the receipt is of another part: {receipt.part}"
    if receipt.part_digest != part.request_digest():
        return "the receipt's digest is not this part's: another part, or changed after the search"
    outputs = [output for output in stored if output.part == part.name]
    if len(outputs) != 1:
        return f"the part has {len(outputs)} stored search outputs, not one"
    if field := receipt_difference(receipt, outputs[0]):
        return f"the receipt differs from the stored search output: {field}"
    if (
        receipt.state in (EnumSearchState.PARTIAL, EnumSearchState.UNREAD)
        or receipt.unreadable
    ):
        return f"the searched list is {receipt.state.value}, not whole"
    if (receipt.state is EnumSearchState.COMPLETE_ZERO) == bool(receipt.candidates):
        return (
            f"a {receipt.state.value} search with {len(receipt.candidates)} candidates"
        )
    if len(receipt.candidates) > receipt.k:
        return f"{len(receipt.candidates)} candidates for K {receipt.k}"
    return None


def look_first_refusal(
    contract: ModelGenerationContract,
    stored: tuple[ModelSearchReceipt, ...],
) -> tuple[str, str] | None:
    """The first part whose decision does not let code be written, with the reason."""
    for part in contract.parts:
        if refusal := _receipt_refusal(part, stored):
            return part.name, refusal
        if refusal := _decision_refusal(part):
            return part.name, refusal
    return None


def _decision_refusal(part: ModelPartSpec) -> str | None:
    lf = part.look_first
    if lf is None or lf.receipt is None:
        return "no decision"
    answered = {a.node for a in lf.answers if a.reason.strip()}
    for candidate in lf.receipt.candidates:
        if candidate.node not in answered:
            if lf.decision == EnumPartDecision.NEW:
                return f"new while a find is unanswered: {candidate.node}"
            return f"a find has no written reason: {candidate.node}"
    if (
        lf.decision == EnumPartDecision.NEW
        and not lf.receipt.candidates
        and not lf.zero_reason.strip()
    ):
        return "new with no candidate has no written reason"
    if lf.decision == EnumPartDecision.NEW:
        if lf.uses:
            return "new uses a present function"
    elif not lf.uses:
        return f"{lf.decision.value} names no function it uses"
    fn_names = {fn.name for fn in part.functions}
    seen: set[str] = set()
    for use in lf.uses:
        if use.function not in fn_names:
            return "not a function of the part"
        if use.function in seen:
            return "used twice"
        seen.add(use.function)
    if lf.decision == EnumPartDecision.REUSE and seen != fn_names:
        return "reuse leaves a function unwired"
    for use in lf.uses:
        if use.node not in answered:
            return f"a used node is neither a find nor named with a reason: {use.node}"
    return None


def wired_body(use: ModelUse, parameters: tuple[str, ...]) -> str:
    """The body of a reused function: one call of the present one."""
    return f"{use.import_line()}\nreturn _reused({', '.join(parameters)})"


__all__ = ["look_first_refusal", "wired_body"]
