# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC7: the headline, the savings view and model-routing price free and local runs alike.

Operator rulings 2026-12-17, "yes free = $0" and "yes local models also $0",
limited by Jonah on 2026-12-18 to routes the routing settings declare free or
local: a run on such a route (``local`` on our own GPUs, ``cheap_frontier``) with
a cost of 0 or none and tokens recorded is spend $0, and a ":free" model id on
any other route stays unpriced. The metering headline reads it through priced_spend; the savings view's
unpriced_call_count and model-routing's unmeasured_cost_count read it in SQL. One
store, three readings, one count. Each case fails on today's dev, where the views
and the headline count these runs as unpriced, and the deliberate break below
proves the comparison can go red.

AC38 (operator ruling 2026-12-24) narrows the ":free" limit: a ":free" model id
with a stored cost of exactly 0 and tokens is spend $0 on any route; with no
stored cost it still stays unpriced.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from omnimarket import pricing
from tests.unit.projection.test_omn26413_one_unpriced_population import (
    _ROUTING_VIEW,
    _SAVINGS_VIEW,
    _counts,
    _measured,
    _mutate,
)
from tests.unit.projection.test_sqlite_delegation_savings_view_omn20008 import (
    _delegation,
    _row,
    _store,
)

_OPENROUTER_FREE = "vendor/neutral-model:free"
_UNLISTED = "vendor/unlisted-model"


def _manifest_paid_model() -> str:
    """A model the real pricing manifest prices above zero; the local store lists it in local_priced_models."""
    table = pricing._load_table()
    return next(
        name
        for name, entry in sorted(table.models.items())
        if entry.input_cost_per_1k > 0 and entry.output_cost_per_1k > 0
    )


def _run(cid: str, model: str, cost: float | None, **fields: Any) -> dict[str, Any]:
    return _delegation(
        cid, model_name=model, delegated_to=model, cost_usd=cost, **fields
    )


# case: (run fields, unpriced count expected in all three readings)
_CASES: dict[str, tuple[dict[str, Any], int]] = {
    # A cloud run on a free OpenRouter model, on the customer's own key: AC38 prices
    # its stored zero at $0 on the tenant_overlay route too, the recorded tier type
    # metered included (dev run 2026-12-24).
    "free_model_off_free_route_zero_cost": (
        {"model": _OPENROUTER_FREE, "cost": 0.0, "cost_tier_name": "tenant_overlay"},
        0,
    ),
    "free_model_off_free_route_zero_cost_metered_type": (
        {
            "model": _OPENROUTER_FREE,
            "cost": 0.0,
            "cost_tier_name": "tenant_overlay",
            "cost_tier_type": "metered",
        },
        0,
    ),
    # With no stored cost it stays unpriced: a missing cost never reads as free.
    "free_model_off_free_route_no_cost": (
        {"model": _OPENROUTER_FREE, "cost": None, "cost_tier_name": "tenant_overlay"},
        1,
    ),
    # The same model on the route the routing settings declare free.
    "free_model_on_frontier_route_no_cost": (
        {"model": _OPENROUTER_FREE, "cost": None, "cost_tier_name": "cheap_frontier"},
        0,
    ),
    # A local run on our own GPUs: the local route, no tier type recorded (as every local store row is).
    "local_route_zero_cost": (
        {"model": _UNLISTED, "cost": 0.0, "cost_tier_name": "local"},
        0,
    ),
    "local_route_no_cost": (
        {"model": _UNLISTED, "cost": None, "cost_tier_name": "local"},
        0,
    ),
    # The recorded tier type wins over the registry.
    "recorded_free_local_type": (
        {
            "model": _UNLISTED,
            "cost": None,
            "cost_tier_name": "cheap_cloud",
            "cost_tier_type": "free_local",
        },
        0,
    ),
    "recorded_metered_type_on_local": (
        {
            "model": _UNLISTED,
            "cost": None,
            "cost_tier_name": "local",
            "cost_tier_type": "metered",
        },
        1,
    ),
    # Still unknown: a positive cost on a free model (OMN-27585), and an unlisted model on a paid route.
    "free_model_positive_cost": (
        {"model": _OPENROUTER_FREE, "cost": 0.01, "cost_tier_name": "tenant_overlay"},
        1,
    ),
    "unlisted_on_paid_route": (
        {"model": _UNLISTED, "cost": None, "cost_tier_name": "cheap_cloud"},
        1,
    ),
    # A paid model's stored zero on the customer's route is not a price (the 2026-12-18 limit).
    "unlisted_zero_on_customer_route": (
        {"model": _UNLISTED, "cost": 0.0, "cost_tier_name": "tenant_overlay"},
        1,
    ),
    # F30 (review 2026-12-25): the same limit holds for a model the manifest prices above zero.
    "listed_paid_zero_on_customer_route": (
        {
            "model": _manifest_paid_model(),
            "cost": 0.0,
            "cost_tier_name": "tenant_overlay",
        },
        1,
    ),
}


def _case_store(tmp_path: Path, case: str) -> Path:
    spec, _ = _CASES[case]
    fields = {k: v for k, v in spec.items() if k not in ("model", "cost")}
    run = _run("case", spec["model"], spec["cost"], **fields)
    return _store(tmp_path, (run,), _measured(run))


@pytest.mark.parametrize("case", sorted(_CASES))
def test_the_three_readings_price_free_and_local_runs_alike(
    tmp_path: Path, case: str
) -> None:
    _, expected = _CASES[case]
    assert _counts(_case_store(tmp_path, case)) == (expected, expected, expected)


def test_a_free_local_run_is_served_at_zero_session_cost(tmp_path: Path) -> None:
    """The savings view serves the local run's session cost as $0, not as not measured."""
    path = _case_store(tmp_path, "local_route_no_cost")
    assert _row(path)["cumulative_local_cost_usd"] == 0
    assert _row(path)["unpriced_call_count"] == 0


@pytest.mark.parametrize("view", [_SAVINGS_VIEW, _ROUTING_VIEW])
@pytest.mark.parametrize(
    "case",
    [
        "free_model_on_frontier_route_no_cost",
        "local_route_no_cost",
        "free_model_off_free_route_zero_cost",
    ],
)
def test_the_comparison_fails_when_a_view_drops_the_free_rule(
    tmp_path: Path, case: str, view: str
) -> None:
    """Positive control: with the view's free clauses removed, the three readings no longer agree."""
    path = _case_store(tmp_path, case)
    _mutate(path, view, r"THEN 0\.0", "THEN NULL")
    headline, savings, routing = _counts(path)
    assert not (headline == savings == routing), (
        case,
        view,
        headline,
        savings,
        routing,
    )
