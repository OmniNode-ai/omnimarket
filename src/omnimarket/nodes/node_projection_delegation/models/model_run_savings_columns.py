# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation_events columns the per-run saving reads (handler_run_savings).

Both writers and the store recompute read exactly these, the local writer and the
recompute one more (LOCAL_RUN_SAVINGS_INPUT_COLUMNS), so a saving describes the inputs
actually written.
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
    # charged, which priced_spend names by the stored source (``metered`` on the
    # tenant overlay tier, positive cost only). Without this column every such run
    # read as unknown spend, whatever it cost (cloud dev 2026-12-21, run 5e953a84:
    # cost_usd 0.00005373, savings_measurement unknown_spend). backend_id stays out:
    # priced_spend's catalogue branch would then measure an unpriced zero as $0.
    "cost_measurement_source",
)

#: OMN-26688 AC3: where a run's stored cost came from. Only the local file has the column, so
#: only its writer and its recompute read it. The shared store's list above never names it.
LOCAL_RUN_SAVINGS_INPUT_COLUMNS: Final[tuple[str, ...]] = (
    *RUN_SAVINGS_INPUT_COLUMNS,
    "price_source",
)

__all__ = ["LOCAL_RUN_SAVINGS_INPUT_COLUMNS", "RUN_SAVINGS_INPUT_COLUMNS"]
