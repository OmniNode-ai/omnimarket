# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation_events columns the per-run saving reads (handler_run_savings).

Both writers and the store recompute read exactly these, so a saving describes
the inputs actually written.
"""

from typing import Final

RUN_SAVINGS_INPUT_COLUMNS: Final[tuple[str, ...]] = (
    "tenant_id",
    "created_at",
    "timestamp",
    "task_type",
    "delegated_to",
    "model_name",
    "tokens_input",
    "tokens_output",
    "cost_usd",
    "terminal_failure_cause",
    # OMN-27474 (operator rulings 2026-12-17, "yes free = $0" and "yes local models also
    # $0"): priced_spend reads the route and the answering model to tell a free or local
    # run. Each is a delegation_events column in Postgres (migrations 0018, 0052) and in
    # every local store; a store without one is read without it.
    "routed_model",
    "cost_tier_name",
    "cost_tier_type",
    # OMN-27474 AC36: a run on the customer's own key is priced by what the provider
    # charged. priced_spend names that price by the stored source (``metered`` on the
    # tenant overlay tier) or by the BYOK backend that answered; without these two
    # columns every such run read as unknown spend, whatever it cost (cloud dev
    # 2026-12-21, run 5e953a84: cost_usd 0.00005373, savings_measurement unknown_spend).
    "cost_measurement_source",
    "backend_id",
)

__all__ = ["RUN_SAVINGS_INPUT_COLUMNS"]
