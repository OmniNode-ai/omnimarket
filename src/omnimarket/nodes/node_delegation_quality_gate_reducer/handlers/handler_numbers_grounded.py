# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``numbers_grounded`` check of the delegation quality gate (OMN-19529).

It moved here from ``handler_quality_gate`` with OMN-28676, which lets the check
also read the files the model was shown.
"""

from __future__ import annotations

import re

from omnimarket.delegation.content_grounding import (
    evaluate_numeric_grounding,
    resolve_numeric_grounding_policy,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.grounding_checks import (
    UNGROUNDED_PREFIX,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_identifier_grounding import (
    ModelUngroundedIdentifier,
)


class HandlerNumbersGrounded:
    """Refuse a number that neither the request nor a file that was read holds."""

    def handle(
        self,
        content: str,
        grounding_source: str | None,
        *,
        files_read: tuple[str, ...] = (),
    ) -> tuple[str | None, bool, tuple[ModelUngroundedIdentifier, ...]]:
        """Run the contract-declared number-grounding check (OMN-19529).

        Returns ``(failure_reason_or_None, evaluated, ungrounded)``. The ungrounded
        numbers are carried as ``ModelUngroundedIdentifier`` rows of class
        ``number`` so they reach the result's existing ``ungrounded_identifiers``
        field -- no new wire key -- rendered ``number:9 (Nine)``.

        ``files_read`` is the text of each file the model was shown (OMN-28676).
        Its numbers count as given too. It decides nothing else: whether the
        check runs, and which counts of a list are honest, is read from
        ``grounding_source`` alone, so a file can turn a refusal into a pass and
        never the reverse. In a file, ``30_000`` is also read as ``30000``, and a
        comma joins digits only in the thousands form, as in ``31,000``.
        """
        policy = resolve_numeric_grounding_policy()
        joined = tuple(
            re.sub(policy.file_grouped_pattern, lambda m: m[0].replace("_", ""), text)
            for text in files_read
        )
        thousands_or_comma = rf"({policy.file_thousands_pattern})|,"
        verdict = evaluate_numeric_grounding(
            content=content,
            grounding_source=grounding_source,
            policy=policy,
            files_read=tuple(
                re.sub(thousands_or_comma, lambda m: m[1] or ", ", text)
                for text in files_read + joined
            ),
        )
        if not verdict.evaluated:
            return None, False, ()
        rows = tuple(
            ModelUngroundedIdentifier(
                class_name="number",
                identifier=item.rendered(),
                looked_up_as=item.value,
            )
            for item in verdict.ungrounded
        )
        if not rows:
            return None, True, ()
        rendered = ", ".join(item.rendered() for item in verdict.ungrounded)
        reason = (
            f"{UNGROUNDED_PREFIX}: {len(rows)} number(s) stated by the response "
            f"occur nowhere in the grounding source and are not marked unverified: "
            f"{rendered}"
        )
        return reason, True, rows


__all__ = ["HandlerNumbersGrounded"]
