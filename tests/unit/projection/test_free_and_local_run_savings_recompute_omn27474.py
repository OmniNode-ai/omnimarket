# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC2/AC7: a store written before the free and local rule gets each free and local run's saving.

Operator rulings 2026-12-17 ("yes free = $0", "yes local models also $0"), limited by Jonah on 2026-12-18 to routes
the routing settings declare free or local: a run on a free_local route with a cost of 0 or none and tokens recorded
is spend $0, and its saving is its tokens at the baseline price. AC38 (2026-12-24) extends that to a ":free" model id
with a stored cost of 0 and tokens recorded on any route, so the customer's tenant_overlay route counts too.
The live writer prices each new run with that rule. A store written before it holds no saving for those runs: the
local dashboard on the lab NUC (209 runs on the ``local`` route, read 2026-12-17) showed every run's Saving as
"Not measured" and the savings view's cumulative saving as $0.00, while the headline read $1.07 saved.

Failure modes, each with a test below:
  F1  the per-run recompute reads a row without its route, so a local run on a model the manifest does not list
      stays unknown;
  F2  the rule's version is unchanged, so a store that recorded the previous rule never recomputes;
  F3  the savings view's cumulative saving and the headline's saving read two figures for one store.
"""

from __future__ import annotations

import hashlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.model_local_install_schema import (
    _manifest_price_lines,
    run_savings_rule_step,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter
from omnimarket.projection.sqlite_metering_summary import (
    refresh_metering_summary,
    resolve_metering_baseline_model,
)
from tests.unit.projection.test_sqlite_delegation_savings_view_omn20008 import (
    _TENANT,
    _call,
    _delegation,
    _row,
    _store,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 12, 17, 18, tzinfo=UTC)
# The per-run rule this branch replaces, as it stood at the merge base.
_PREVIOUS_RULE = "2026-11-19: priced by the model that ran (model_name, then delegated_to), spend from a named price only"
_UNLISTED = "vendor/unlisted-model"
_OPENROUTER_FREE = "vendor/neutral-model:free"


def _previous_rule_step() -> str:
    prices = _manifest_price_lines()
    assert prices is not None
    return (
        "omn25863_run_savings_rule_"
        + hashlib.sha256("\n".join([_PREVIOUS_RULE, *prices]).encode()).hexdigest()[:16]
    )


def _store_from_before(tmp_path: Path) -> Path:
    runs: tuple[dict[str, Any], ...] = (
        # A run on our own GPUs: the local route, a model the manifest does not list, no stored cost.
        _delegation(
            "local",
            model_name=_UNLISTED,
            delegated_to=_UNLISTED,
            cost_usd=None,
            cost_tier_name="local",
        ),
        # A cloud run on a free OpenRouter model, on the route the routing settings declare free.
        _delegation(
            "free",
            model_name=_OPENROUTER_FREE,
            delegated_to=_OPENROUTER_FREE,
            cost_usd=0.0,
            cost_tier_name="cheap_frontier",
        ),
        # The same free model on the customer's tenant_overlay route: not a declared free route, but AC38 counts it.
        _delegation(
            "free_off_route",
            model_name=_OPENROUTER_FREE,
            delegated_to=_OPENROUTER_FREE,
            cost_usd=0.0,
            cost_tier_name="tenant_overlay",
        ),
        # A paid model off the price list stays unknown.
        _delegation(
            "unpriced",
            model_name=_UNLISTED,
            delegated_to=_UNLISTED,
            cost_usd=None,
            cost_tier_name="cheap_cloud",
        ),
    )
    path = _store(
        tmp_path, runs, tuple(_call(str(r["correlation_id"]), "measured") for r in runs)
    )
    with sqlite3.connect(path) as conn:
        # What the previous rule stored, with only the previous rule's step recorded.
        conn.execute(
            "UPDATE delegation_events SET modelled_savings_usd = NULL, savings_measurement = 'unknown_spend'"
        )
        conn.execute(
            "DELETE FROM omnimarket_sqlite_store_steps WHERE step GLOB 'omn25863_run_savings_rule_*'"
        )
        conn.execute(
            "INSERT INTO omnimarket_sqlite_store_steps (step, applied_at) VALUES (?, ?)",
            (_previous_rule_step(), _NOW.isoformat()),
        )
    return path


def _stored(path: Path) -> dict[str, tuple[Any, Any]]:
    with sqlite3.connect(path) as conn:
        return {
            str(cid): (saving, measurement)
            for cid, saving, measurement in conn.execute(
                "SELECT correlation_id, modelled_savings_usd, savings_measurement FROM delegation_events"
            )
        }


def test_f2_the_rule_version_names_a_new_step() -> None:
    assert run_savings_rule_step() != _previous_rule_step()


def test_f1_f2_opening_the_store_prices_each_free_and_local_run(tmp_path: Path) -> None:
    path = _store_from_before(tmp_path)
    SqliteDatabaseAdapter(path)._connect().close()
    stored = _stored(path)
    for cid in ("local", "free", "free_off_route"):
        saving, measurement = stored[cid]
        assert measurement == "measured", cid
        assert saving is not None, cid
        assert float(saving) > 0, cid
    assert stored["unpriced"] == (None, "unknown_spend")


def test_f3_the_savings_view_and_the_headline_read_one_saving(tmp_path: Path) -> None:
    path = _store_from_before(tmp_path)
    SqliteDatabaseAdapter(path)._connect().close()
    rows = refresh_metering_summary(
        path, _TENANT, resolve_metering_baseline_model().model, _NOW
    )
    [headline] = [r for r in rows if r.window_kind == "all"]
    assert headline.savings_usd is not None
    assert float(headline.savings_usd) > 0
    assert _row(path)["cumulative_savings_usd"] == pytest.approx(
        float(headline.savings_usd)
    )
