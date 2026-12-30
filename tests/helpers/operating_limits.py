# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operating limits a test runs under, and a settings store holding them (OMN-28340).

The live limits are only in the settings store. These are a test's own values, never a fallback for live code.
"""

from __future__ import annotations

from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits

CLOSER_LIMITS: dict[str, object] = {
    "check_timeout_s": 240,
    "verify_timeout_s": 900,
    "ticket_call_timeout_s": 90,
    "projection_read_timeout_s": 5,
    "batch_width": 4,
    "run_budget_s": 4320,
    "unrun_retry_wait_s": 200,
    "unrun_max_tries": 3,
    "unrun_write_reserve_s": 150,
}
GATE_LIMITS: dict[str, object] = {
    "ticket_read_bound_s": 60,
    "clone_freshness_bound_s": 150,
    "item_bound_s": 300,
}
HEAL_LIMITS: dict[str, object] = {"autobind_max_per_head": 3}


def limits(**changed: object) -> ModelSprintCloserRunLimits:
    return ModelSprintCloserRunLimits.model_validate({**CLOSER_LIMITS, **changed})


class LimitsStore:
    """A settings store holding the limits records; a test edits ``records`` to change what is stored."""

    def __init__(self) -> None:
        self.records: dict[str, object] = {
            "sprint_closer_limits": dict(CLOSER_LIMITS),
            "dod_verify_gate_limits": dict(GATE_LIMITS),
            "pr_landing_heal_limits": dict(HEAL_LIMITS),
        }

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        document = self.records.get(overlay_id)
        if isinstance(document, Exception):
            raise document
        return None if document is None else {"document": document}
