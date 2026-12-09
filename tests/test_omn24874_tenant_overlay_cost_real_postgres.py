# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24874 on Postgres: a tenant overlay run priced by its terminal is stored with that cost.

A run on a customer's own key carries the tier name ``tenant_overlay``, which the routing registry declares no cost model
for. The terminal prices it from the catalogue's declared model price; the projection must store that cost (booked
``metered``) rather than the zero its own re-measurement yields, and a tenant overlay run its terminal left unpriced still
stores NULL. The database is the INTEGRATION_POSTGRES_* one CI configures; the module skips without one.
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

from omnimarket.nodes.node_projection_delegation.handlers import byok_actual_cost
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _budgeted_tier,
    _provisioned_runner,
    _real_delegation_completed_payload,
)

_SELECT = (
    "SELECT cost_usd, cost_measurement_source, cost_tier_name FROM delegation_events "
    "WHERE correlation_id = $1"
)
_TENANT = "beta-business-proof"
_TIER = "tenant_overlay"


async def _complete(
    runner: DelegationProjectionRunner,
    *,
    cost: float,
    model: str | None = None,
    endpoint_url: str | None = None,
) -> str:
    cid = str(uuid4())
    payload = _real_delegation_completed_payload(correlation_id=cid, tenant_id=_TENANT)
    payload["cumulative_attempt_cost"] = cost
    payload["final_attempt_cost"] = cost
    payload["cost_tier_name"] = _TIER
    if model is not None:
        payload["model_used"] = model
    if endpoint_url is not None:
        payload["endpoint_url"] = endpoint_url
    assert await runner.project_event(
        runner._topic_delegation_completed,
        payload,
        MessageMeta(partition=0, offset=0, fallback_id=cid),
    )
    return cid


@pytest.mark.integration
async def test_a_priced_tenant_overlay_run_is_stored_with_its_cost() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(runner, cost=0.000145)
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["cost_tier_name"] == _TIER
        assert row["cost_usd"] is not None
        assert float(row["cost_usd"]) == pytest.approx(0.000145)
        assert row["cost_measurement_source"] == "metered"


@pytest.mark.integration
async def test_an_unpriced_tenant_overlay_run_is_still_stored_as_null() -> None:
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(runner, cost=0.0)
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["cost_measurement_source"] == "no_cost_model"
        assert row["cost_usd"] is None


@pytest.mark.integration
async def test_a_zero_cost_terminal_on_a_byok_endpoint_is_priced_and_stored_metered() -> (
    None
):
    # omnimarket#6331's case, on Postgres: the terminal arrives with cost 0 and names the catalogue BYOK endpoint (a real
    # terminal carries its endpoint_url, never a backend_id).
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(
            runner,
            cost=0.0,
            model="glm-5.3-flash",
            endpoint_url="https://api.z.ai/api/paas/v4/chat/completions",
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["cost_measurement_source"] == "metered"
        assert row["cost_usd"] is not None
        assert float(row["cost_usd"]) > 0.0


@pytest.mark.integration
async def test_a_zero_cost_terminal_on_openrouter_with_a_models_dev_priced_model_is_stored_metered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # OMN-26953: the catalogue declares no price for this OpenRouter model, so the terminal's own endpoint lookup priced it at
    # 0.0 and the run was stored with no cost. byok_priced_actual_cost now resolves the catalogue row from the endpoint (a real
    # terminal carries no backend_id) and prices the model from models.dev, so the run is stored metered with a positive cost.
    # The suite serves no models.dev copy (conftest empties the index), so the test serves the one price it needs, as the
    # unit tests of this change do.
    monkeypatch.setattr(
        byok_actual_cost,
        "models_dev_price_with_read_time",
        lambda _provider, model: (
            ((Decimal("1"), Decimal("2")), "2026-12-02T11:56:57+00:00")
            if model == "openrouter/stub-coder"
            else None
        ),
    )
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(
            runner,
            cost=0.0,
            model="openrouter/stub-coder",
            endpoint_url="https://openrouter.ai/api/v1/chat/completions",
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["cost_measurement_source"] == "metered"
        assert row["cost_usd"] is not None
        assert float(row["cost_usd"]) > 0.0


@pytest.mark.integration
async def test_a_zero_cost_terminal_naming_an_endpoint_but_no_model_is_stored_unpriced() -> (
    None
):
    # A terminal that carries the catalogue BYOK endpoint but no model identity has no declared price to read: the projection
    # must hand the price lookup an empty model (never None) and store the run unpriced, as it does for an undeclared model.
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(
            runner,
            cost=0.0,
            model="",
            endpoint_url="https://api.z.ai/api/paas/v4/chat/completions",
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
        assert row is not None
        assert row["cost_measurement_source"] == "no_cost_model"
        assert row["cost_usd"] is None


_BUDGET_SELECT = "SELECT count(*) FROM delegation_budget_state WHERE tenant_id = $1"
_BUDGET_TIERS = (
    "SELECT cost_tier_name FROM delegation_budget_state WHERE tenant_id = $1"
)


@pytest.mark.integration
async def test_own_key_spend_never_draws_the_ceiling_budget_state_on_postgres() -> None:
    # Own-key spend is not the platform's: even when a registry declares a cap for the tier name, resolve_tier_cost returns
    # None for tenant_overlay, so the async ceiling reader reads it as not budgeted and writes no delegation_budget_state row
    # for it. The control is the same call with only the tier changed
    # (``metered``, headroom 0.0, the same cost), so a row it writes is down to the tier rule alone.
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        registry = SimpleNamespace(
            tiers=[
                SimpleNamespace(name=name, cost=_budgeted_tier())
                for name in (_TIER, "ceiling-budgeted")
            ]
        )
        with patch("omnimarket.pricing._load_routing_config", return_value=registry):
            for tier in (_TIER, "ceiling-budgeted"):
                await runner._materialize_budget_state_async(
                    correlation_id=str(uuid4()),
                    cost_tier_name=tier,
                    cost_measurement_source="metered",
                    budget_headroom_consumed_usd=0.0,
                    cost_usd=0.000145,
                    tenant_id=_TENANT,
                    timestamp=None,
                )
                if tier == _TIER:
                    assert await admin_conn.fetchval(_BUDGET_SELECT, _TENANT) == 0
            assert await admin_conn.fetchval(_BUDGET_SELECT, _TENANT) == 1
            rows = await admin_conn.fetch(_BUDGET_TIERS, _TENANT)
            assert [r["cost_tier_name"] for r in rows] == ["ceiling-budgeted"]
