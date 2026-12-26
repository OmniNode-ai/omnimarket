# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rule a run passes before any code: what each part reuses, composes, extends or writes new (OMN-28527).

Whether a used function is present is not decided here: the import test runs each use's import line before the
first model call.
"""

from __future__ import annotations

from omnimarket.models.function_generation import ModelGenerationContract
from omnimarket.models.function_generation.model_look_first import (
    EnumPartDecision,
    ModelUse,
)


def look_first_refusal(contract: ModelGenerationContract) -> tuple[str, str] | None:
    """The first part whose decision does not let code be written, with the reason."""
    for part in contract.parts:
        lf = part.look_first
        if lf is None:
            return part.name, "no decision"
        if lf.decision == EnumPartDecision.NEW:
            for node in lf.found:
                answered = any(a.node == node and a.reason.strip() for a in lf.answers)
                if not answered:
                    return part.name, f"new while a find is unanswered: {node}"
            if lf.uses:
                return part.name, "new uses a present function"
        else:
            for node in lf.found:
                answered = any(a.node == node and a.reason.strip() for a in lf.answers)
                if not answered:
                    return part.name, f"a find has no written reason: {node}"
            if not lf.uses:
                return part.name, f"{lf.decision.value} names no function it uses"
        fn_names = {fn.name for fn in part.functions}
        for use in lf.uses:
            if use.function not in fn_names:
                return part.name, "not a function of the part"
        seen: set[str] = set()
        for use in lf.uses:
            if use.function in seen:
                return part.name, "used twice"
            seen.add(use.function)
        if lf.decision == EnumPartDecision.REUSE:
            for fn in part.functions:
                if fn.name not in seen:
                    return part.name, "reuse leaves a function unwired"
    return None


def wired_body(use: ModelUse, parameters: tuple[str, ...]) -> str:
    """The body of a reused function: one call of the present one."""
    return f"{use.import_line()}\nreturn _reused({', '.join(parameters)})"


__all__ = ["look_first_refusal", "wired_body"]
