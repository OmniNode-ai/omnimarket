# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC35 (OMN-26620): the savings recompute loads the pricing manifest once.

On a copy of a real store (4,916 runs) the upgrade took 121 s, because every
stored run re-read the manifest.

Failure modes:
  US1  the manifest is loaded once per stored run.
  US2  loading it once changes what is written for a priced, an unpriced, a
       refused or an undated run.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest
from omnibase_infra.models.pricing.model_pricing_table import ModelPricingTable

from omnimarket import pricing
from omnimarket.models.model_local_install_schema import recompute_run_savings
from omnimarket.nodes.node_projection_delegation.handlers.handler_run_savings import (
    RUN_SAVINGS_DERIVED_COLUMNS,
    RUN_SAVINGS_INPUT_COLUMNS,
    modelled_run_savings_columns,
)

pytestmark = [pytest.mark.unit]

_STAMP = "2026-11-30T10:00:00+00:00"


def _runs(count: int) -> list[dict[str, object]]:
    """Priced, unpriced, refused, undated and token-less runs in turn."""
    priced = pricing.DEFAULT_FRONTIER_COMPARISON_MODELS[0]
    kinds: list[dict[str, object]] = [
        {"model_name": priced, "cost_usd": "0.002"},
        {"model_name": "a-model-with-no-price", "cost_usd": "0.5"},
        {"model_name": priced, "terminal_failure_cause": "returned_to_caller"},
        {"model_name": priced, "created_at": None, "timestamp": None},
        {"model_name": priced, "tokens_input": 0, "tokens_output": 0},
        {"delegated_to": priced, "cost_usd": "0"},
    ]
    base: dict[str, object] = {
        "tenant_id": "tenant",
        "created_at": _STAMP,
        "timestamp": _STAMP,
        "task_type": "code_generation",
        "delegated_to": "local-url",
        "model_name": None,
        "tokens_input": 1200,
        "tokens_output": 340,
        "cost_usd": None,
        "terminal_failure_cause": None,
        # OMN-27474: the route columns the per-run saving reads; a metered route, so the
        # unpriced kinds above stay unpriced.
        "routed_model": None,
        "cost_tier_name": "cheap_cloud",
        "cost_tier_type": "",
        # OMN-27474 AC36: no recorded cost source, as on a store from before it.
        "cost_measurement_source": None,
    }
    return [
        {**base, **kinds[at % len(kinds)], "correlation_id": f"run-{at}"}
        for at in range(count)
    ]


def _store(runs: list[dict[str, object]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    columns = ("correlation_id", *RUN_SAVINGS_INPUT_COLUMNS)
    declared = ", ".join((*columns, *RUN_SAVINGS_DERIVED_COLUMNS))
    conn.execute(f"CREATE TABLE delegation_events ({declared})")
    conn.executemany(
        f"INSERT INTO delegation_events ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' * len(columns))})",
        [tuple(run[c] for c in columns) for run in runs],
    )
    return conn


@pytest.mark.timeout(600)
def test_recompute_loads_pricing_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """US1: 5,000 runs, one load."""
    conn = _store(_runs(5000))
    pricing.resolve_baseline_model(overlay={}, store={})  # the process's own table
    original = ModelPricingTable.from_yaml
    loads: list[int] = []

    def counted(*args: Any, **kwargs: Any) -> ModelPricingTable:
        loads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(ModelPricingTable, "from_yaml", counted)
    recompute_run_savings(conn)
    assert len(loads) == 1
    written = conn.execute(
        "SELECT COUNT(*) FROM delegation_events WHERE savings_measurement IS NOT NULL"
    ).fetchone()[0]
    assert written == 5000


@pytest.mark.timeout(120)
def test_recompute_same_result_as_per_row() -> None:
    """US2: each derived column of each run, against the per-run rule on its own."""
    runs = _runs(60)
    expected = {
        run["correlation_id"]: tuple(
            modelled_run_savings_columns(run)[c] for c in RUN_SAVINGS_DERIVED_COLUMNS
        )
        for run in runs
    }
    conn = _store(runs)
    recompute_run_savings(conn)
    written = {
        row[0]: tuple(row[1:])
        for row in conn.execute(
            f"SELECT correlation_id, {', '.join(RUN_SAVINGS_DERIVED_COLUMNS)} "
            "FROM delegation_events"
        )
    }
    assert written == expected
    # The fixture holds each case the rule tells apart.
    figures = [values[0] for values in written.values()]
    assert any(figure is not None for figure in figures)
    assert any(figure is None for figure in figures)
    assert len({values[3] for values in written.values()}) >= 3
