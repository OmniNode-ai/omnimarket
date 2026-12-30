# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Guard facts that hold nothing, for the closer tests whose subject is something else (OMN-28270)."""

from typing import Any

from omnimarket.models.closer_guard_facts import ModelCloserGuardFacts

CLEAR_GUARD_FACTS = ModelCloserGuardFacts(
    excluded_ticket_ids=(),
    children=(),
    description="",
    attachment_urls=(),
    pull_requests=(),
    state_history=(),
    closer_actor_id="closer",
)


def with_clear_facts(payload: dict[str, Any]) -> dict[str, Any]:
    """Give a flip or ticket decision the facts that hold nothing, when it names none."""
    if payload.get("kind") not in ("flip_decision", "decide_ticket"):
        return payload
    return {"guard_facts": CLEAR_GUARD_FACTS.model_dump(mode="json"), **payload}
