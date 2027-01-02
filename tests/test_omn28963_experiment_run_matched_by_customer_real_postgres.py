# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28963: an experiment run is matched by customer and run number.

Steps 106 and 107 leave the estimate of an experiment run out of the savings
views by matching the run number alone, so one customer's experiment run also
removes another customer's estimate under the same number. Step 108 matches the
customer too.

A run number is ``delegation_events.correlation_id``, which the estimate stores
as ``session_id``. The reads here bypass row level security (the fixture role),
so each view is judged on its own text.
"""

from __future__ import annotations

import uuid
from typing import Any

import asyncpg
import pytest

from tests.test_omn17426_savings_aggregate_views_per_tenant import (
    HOUSE_SLUG,
    HOUSE_UUID,
    OVERVIEW,
    SAVINGS,
)
from tests.test_omn27064_savings_view_step_line_real_postgres import (
    _ESTIMATE,
    _EVENT,
    SERIES,
    line,
)

pytestmark = pytest.mark.integration

__all__ = ["line"]

CUSTOMER_A = uuid.UUID("a4444444-4444-4444-8444-444444444444")
CUSTOMER_B = uuid.UUID("b4444444-4444-4444-8444-444444444444")
RUN = "shared-run-number"
_VIEWS = (SAVINGS, OVERVIEW, SERIES)
_BEFORE_THE_STEP = (
    "106_savings_views_exclude_experiment.sql",
    "107_delegation_savings_byok_price.sql",
)


async def _run(
    conn: asyncpg.Connection, tenant: uuid.UUID, data_source: str = "real"
) -> None:
    await conn.execute(_EVENT, RUN, tenant, 0.25, "metered", "cheap_cloud", data_source)


async def _estimate(
    conn: asyncpg.Connection, tenant: str, model: str = "unlisted-model"
) -> None:
    # Each customer names a model of its own: the estimate's identity key holds
    # the session, time and models.
    sql = _ESTIMATE.replace("'unlisted-model'", f"'{model}'")
    await conn.execute(sql, RUN, tenant)


async def _served_to(
    conn: asyncpg.Connection, view: str, tenant: uuid.UUID
) -> list[dict[str, Any]]:
    rows = await conn.fetch(f"SELECT * FROM {view} WHERE tenant_id = $1", str(tenant))
    return [{k: v for k, v in dict(r).items() if k != "captured_at"} for r in rows]


async def _let_two_customers_hold_one_run_number(conn: asyncpg.Connection) -> None:
    """Drop the key on the run number alone, in this throwaway schema only."""
    await conn.execute(
        "ALTER TABLE delegation_events "
        "DROP CONSTRAINT delegation_events_correlation_id_key"
    )


@pytest.mark.parametrize("line", [None], ids=("whole-line",), indirect=True)
@pytest.mark.parametrize("view", _VIEWS)
async def test_another_customers_estimate_stays(
    line: asyncpg.Connection, view: str
) -> None:
    await _estimate(line, str(CUSTOMER_B))
    before = await _served_to(line, view, CUSTOMER_B)
    assert before, f"positive control: {view} serves customer B's estimate"

    await _run(line, CUSTOMER_A, "experiment")

    assert await _served_to(line, view, CUSTOMER_B) == before


@pytest.mark.parametrize("line", [None], ids=("whole-line",), indirect=True)
@pytest.mark.parametrize("view", _VIEWS)
async def test_two_customers_share_one_run_number(
    line: asyncpg.Connection, view: str
) -> None:
    await _let_two_customers_hold_one_run_number(line)
    await _run(line, CUSTOMER_B)
    await _estimate(line, str(CUSTOMER_B))
    before = await _served_to(line, view, CUSTOMER_B)
    assert before, f"positive control: {view} serves customer B's run"

    await _run(line, CUSTOMER_A, "experiment")
    await _estimate(line, str(CUSTOMER_A), "other-model")

    assert await _served_to(line, view, CUSTOMER_B) == before
    # Customer A's own experiment run and its estimate stay left out.
    assert await _served_to(line, view, CUSTOMER_A) == []


@pytest.mark.parametrize("line", [None], ids=("whole-line",), indirect=True)
@pytest.mark.parametrize("view", _VIEWS)
async def test_the_house_estimate_is_matched_under_its_other_spelling(
    line: asyncpg.Connection, view: str
) -> None:
    """The estimate stores the house customer as a slug, the run as a uuid."""
    await _run(line, HOUSE_UUID, "experiment")
    await _estimate(line, HOUSE_SLUG)

    assert await _served_to(line, view, HOUSE_UUID) == []


@pytest.mark.parametrize(
    "line", _BEFORE_THE_STEP, ids=("up-to-106", "up-to-107"), indirect=True
)
@pytest.mark.parametrize("view", _VIEWS)
async def test_the_steps_before_108_drop_the_other_customers_estimate(
    line: asyncpg.Connection, view: str
) -> None:
    """The failing control: on 106 and 107 the run number alone matches."""
    await _estimate(line, str(CUSTOMER_B))
    assert await _served_to(line, view, CUSTOMER_B)

    await _run(line, CUSTOMER_A, "experiment")

    assert await _served_to(line, view, CUSTOMER_B) == []


@pytest.mark.parametrize("line", [None], ids=("whole-line",), indirect=True)
@pytest.mark.parametrize("view", _VIEWS)
async def test_the_replaced_view_still_reads_as_its_invoker(
    line: asyncpg.Connection, view: str
) -> None:
    options = await line.fetchval(
        "SELECT c.reloptions FROM pg_class c JOIN pg_namespace n "
        "ON n.oid = c.relnamespace "
        "WHERE c.relname = $1 AND n.nspname = current_schema()",
        view,
    )
    assert options is not None, f"{view} declares no reloptions at all"
    assert "security_invoker=true" in options, f"{view}: {options}"
