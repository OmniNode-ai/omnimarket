# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Say per asked label whether the ticket contract binds it, live, with the quoted words. Pure.

Extracted from the read-first handler (OMN-28678): the same reading, the same order of refusals and the same
reason strings. The caller decides what a refusal means.
"""

from __future__ import annotations

import re

import yaml

from omnimarket.enums.enum_prior_delivery_state import EnumPriorDeliveryState
from omnimarket.models.model_prior_delivery_comparison import (
    ModelAskedLabel,
    ModelLabelComparison,
    ModelPriorDeliveryComparisonRequest,
    ModelPriorDeliveryComparisonResult,
)
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.occ_contract_pin import canonical_ac_label
from omnimarket.occ_criterion_units import DEFAULT_CRITERION_POLICY

LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")

_UNBOUND = "no contract binds the requirement"
_UNREADABLE = "the contract could not be read"
_OTHER_WORDS = "the contract holds other words for it"
_TWO_QUOTES = "two different quotes of one label"


def _criterion_words(text: str, label: str) -> str:
    """A criterion's words before its falsifier, without label, white space, link marks, backticks and bold marks."""
    cut = max(
        text.lower().rfind(marker)
        for marker in DEFAULT_CRITERION_POLICY.falsifier_markers
    )
    words = text[:cut] if cut >= 0 else text
    words = "".join(re.sub(r"`|\*\*|__", "", LINK_RE.sub(r"\1", words)).split())
    words = re.sub(rf"^{re.escape(label)}(?!\d)", "", words, flags=re.IGNORECASE)
    return words.strip(":-\u2013\u2014.;,(")


def _compare(
    ticket_contract: str | None, asked: ModelAskedLabel
) -> ModelLabelComparison:
    label = asked.label

    def answer(state: EnumPriorDeliveryState, reason: str) -> ModelLabelComparison:
        return ModelLabelComparison(label=label, state=state, reason=reason)

    wanted = canonical_ac_label(label)
    try:
        contract = yaml.safe_load(ticket_contract or "")
        items = [i for i in contract["dod_evidence"] if isinstance(i, dict)]
        retired = resolve_retirements(items).pairs
        bindings = [
            (item["id"], bound)
            for item in items
            for raw in item.get("binds_ac") or ()
            if (bound := canonical_ac_label(str(raw)))
            and (item["id"], bound) not in retired
        ]
        held = [
            entry if isinstance(entry, str) else str(entry["statement"])
            for requirement in contract.get("requirements") or ()
            for entry in requirement["acceptance"]
            if canonical_ac_label(entry if isinstance(entry, str) else str(entry["id"]))
            == wanted
        ]
    except (yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError):
        return answer(EnumPriorDeliveryState.UNREADABLE, _UNREADABLE)
    live = {bound for _, bound in bindings}
    if wanted not in live:
        others = ", ".join(sorted(live))
        return answer(
            EnumPriorDeliveryState.NOT_BOUND,
            f"the contract binds only other requirements ({others})"
            if others
            else _UNBOUND,
        )
    words = _criterion_words(asked.statement, label)
    if (
        not words
        or not held
        or any(_criterion_words(one, label) != words for one in held)
    ):
        return answer(EnumPriorDeliveryState.NOT_BOUND, _OTHER_WORDS)
    return ModelLabelComparison(
        label=label,
        state=EnumPriorDeliveryState.BOUND,
        binding_ids=tuple(
            dict.fromkeys(str(item) for item, bound in bindings if bound == wanted)
        ),
        statement=asked.statement,
    )


class HandlerPriorDeliveryComparison:
    """One answer per distinct label; a label quoted twice in two different ways is not read."""

    def handle(
        self, request: ModelPriorDeliveryComparisonRequest
    ) -> ModelPriorDeliveryComparisonResult:
        quoted: dict[str, list[ModelAskedLabel]] = {}
        for asked in request.asked:
            quoted.setdefault(asked.label, []).append(asked)
        return ModelPriorDeliveryComparisonResult(
            labels=tuple(
                _compare(request.contract_text, entries[0])
                if len({entry.statement for entry in entries}) == 1
                else ModelLabelComparison(
                    label=label,
                    state=EnumPriorDeliveryState.UNREADABLE,
                    reason=_TWO_QUOTES,
                )
                for label, entries in quoted.items()
            )
        )
