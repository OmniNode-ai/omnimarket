# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Guard facts that hold nothing, for the closer tests whose subject is something else (OMN-28270)."""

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
