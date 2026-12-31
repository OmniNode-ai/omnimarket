# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cloud record counts a run at the price in the provider's own list (OMN-26688 AC20).

The writer of the record, on a real migrated Postgres (the INTEGRATION_POSTGRES_* database
that CI configures; the module skips without one). The list is one that ``refresh-prices``
kept on the same computer; the table that the cloud gets its prices from is a later change.

Failure modes, listed before the tests. "Guard" passes on the code before the change too:
  O1  the record stores a fixed price although the provider's list states another
  O2  guard: the charge that the provider reported no longer comes first
  P3  the list of one provider prices the same model name of another
  P4  guard: a damaged kept list loses the record of the run
"""

from __future__ import annotations

import logging
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing import byok_model_discovery, byok_provider_backends
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _provisioned_runner,
    _real_delegation_completed_payload,
)
from tests.test_omn24874_tenant_overlay_cost_real_postgres import _SELECT, _complete
from tests.unit.routing.test_omn26688_live_prices import (
    _FIXED,
    _REAL_LIST_READ,
    LISTED,
    _kept,
    _Net,
    write_artifact,
)
from tests.unit.routing.test_omn26688_ten_providers import _MODEL


def _tokens() -> tuple[int, int]:
    payload = _real_delegation_completed_payload(
        correlation_id="unused", tenant_id="beta-business-proof"
    )
    return int(str(payload["prompt_tokens"])), int(str(payload["completion_tokens"]))


def _cost(prices: tuple[str, str] | tuple[Decimal, Decimal]) -> float:
    tokens_in, tokens_out = _tokens()
    whole = tokens_in * Decimal(prices[0]) + tokens_out * Decimal(prices[1])
    return float(whole / 1_000_000)


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Net:
    """All three lists are read and kept, and every model has a fixed price too."""
    net = _Net()
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", net)
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _REAL_LIST_READ)
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _FIXED
    )
    for provider in LISTED:
        model_catalog.list_and_remember_models(provider, "a made-up key")
        assert _kept(provider).is_file()
    net.sent.clear()
    return net


def _endpoint(provider: str) -> str:
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    return backend.endpoint_url


@pytest.mark.integration
@pytest.mark.parametrize("provider", LISTED)
async def test_ac20_the_cloud_record_has_the_price_of_the_providers_own_list(
    provider: str, kept: _Net, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """O1, P3. The terminal names the address and the model and has no cost of its own."""
    caplog.set_level(logging.INFO)
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(
            runner, cost=0.0, model=_MODEL, endpoint_url=_endpoint(provider)
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
    assert row is not None
    assert float(row["cost_usd"]) == pytest.approx(_cost(LISTED[provider]))
    assert row["cost_measurement_source"] == "metered"
    assert kept.sent == []
    (line,) = [m for m in caplog.messages if m.startswith("BYOK call priced")]
    said = dict(part.split("=", 1) for part in line.split() if "=" in part)
    assert said["price_source"] == provider
    assert said["price_read_at"] != "None"
    write_artifact(
        tmp_path,
        "the cloud record",
        {
            provider: {
                "listed_usd_per_1m": LISTED[provider],
                "fixed_usd_per_1m": [str(p) for p in _FIXED],
                "cost_usd": str(row["cost_usd"]),
                "source": said["price_source"],
                "read_at": said["price_read_at"],
            }
        },
    )


@pytest.mark.integration
async def test_ac20_the_cloud_record_keeps_the_charge_that_the_provider_reported(
    kept: _Net,
) -> None:
    """O2, guard."""
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(
            runner, cost=0.5, model=_MODEL, endpoint_url=_endpoint("openrouter")
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
    assert row is not None
    assert float(row["cost_usd"]) == pytest.approx(0.5)


@pytest.mark.integration
async def test_ac20_a_damaged_kept_list_does_not_lose_the_cloud_record(
    kept: _Net,
) -> None:
    """P4, guard. The next price in the order counts."""
    _kept("openrouter").write_bytes(b'{"provider": "openr')
    async with _provisioned_runner() as (runner, admin_conn, _schema):
        cid = await _complete(
            runner, cost=0.0, model=_MODEL, endpoint_url=_endpoint("openrouter")
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
    assert row is not None
    assert float(row["cost_usd"]) == pytest.approx(_cost(_FIXED))
