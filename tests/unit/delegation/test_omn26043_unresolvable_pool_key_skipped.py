# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pool key with no resolvable secret is skipped, never the route's key (OMN-26043).

On the dev lane on 2026-11-28 the dev check tenant (cli-run-a) held four live
OpenRouter keys; one of them, ``cred_cli-run-a_openrouter_c415560b...``, has no
secret in the lane store. The selector hashes the correlation id over the sorted
refs, so any run whose hash landed on it ended ``failed`` with
"Failed to resolve secret from Infisical" (checks C28 and C29, about one run in
four). Operator ruling 2026-11-28T21:48:49Z: a failing OpenRouter key skips, it
does not break the run. The pool keeps to the customer's own provider: a tenant
whose every key is unresolvable still fails closed (OMN-17372 ruling 3).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_delegation_routing_reducer.tenant_key_selection import (
    TENANT_CREDENTIALS_TABLE,
    _select_pool_secret_ref,
)
from omnimarket.routing.tenant_overlay_resolver import TENANT_OVERLAY_TABLE

pytestmark = pytest.mark.unit

TENANT = "8044e4eb-0e41-4f94-ad61-ab63064f4198"
NOW = datetime(2026, 11, 28, 21, 20, tzinfo=UTC)
STALE = "cred_cli-run-a_openrouter_c415560b00000000000000000000aaaa"
LIVE_A = "cred_8044e4eb-0e41-4f94-ad61-ab63064f4198_openrouter_3dd32b47aaaa"
LIVE_B = "cred_8044e4eb-0e41-4f94-ad61-ab63064f4198_openrouter_5c690c7dbbbb"
# Recomputed from sha256(correlation) over the sorted refs: this id lands on STALE.
LANDS_ON_STALE = "05c7f314-c28e-4a1d-9b0e-000000000001"


class _Catalog:
    def __init__(self, refs: list[str]) -> None:
        self._rows = [
            {
                "tenant_id": TENANT,
                "provider": "openrouter",
                "api_key_ref": ref,
                "revoked_at": None,
                "expires_at": None,
                "bound_host": None,
            }
            for ref in refs
        ]

    def query(
        self, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        if table != TENANT_CREDENTIALS_TABLE:
            return []
        return [
            dict(r)
            for r in self._rows
            if all(r.get(k) == v for k, v in (filters or {}).items())
        ]


def _pick(
    refs: list[str], resolvable: set[str], selector: str, **kw: Any
) -> str | None:
    return _select_pool_secret_ref(
        _Catalog(refs),
        tenant_id=TENANT,
        provider="openrouter",
        overlay_secret_ref=refs[0],
        selector_key=selector,
        now=NOW,
        secret_resolvable=lambda ref: ref in resolvable,
        **kw,
    )


def _selector_landing_on(refs: list[str], target: str) -> str:
    """A correlation id whose hash lands on ``target`` with no secret check."""
    for i in range(10_000):
        sel = f"{i:08d}-0000-4000-8000-000000000000"
        got = _select_pool_secret_ref(
            _Catalog(refs),
            tenant_id=TENANT,
            provider="openrouter",
            overlay_secret_ref=refs[0],
            selector_key=sel,
            now=NOW,
        )
        if got == target:
            return sel
    raise AssertionError("no selector found")


def test_positive_control_unchecked_pool_lands_on_the_stale_key() -> None:
    refs = [STALE, LIVE_A, LIVE_B]
    sel = _selector_landing_on(refs, STALE)
    assert (
        _select_pool_secret_ref(
            _Catalog(refs),
            tenant_id=TENANT,
            provider="openrouter",
            overlay_secret_ref=refs[0],
            selector_key=sel,
            now=NOW,
        )
        == STALE
    )


def test_a_selection_that_lands_on_the_stale_key_skips_to_a_resolvable_one() -> None:
    refs = [STALE, LIVE_A, LIVE_B]
    sel = _selector_landing_on(refs, STALE)
    got = _pick(refs, {LIVE_A, LIVE_B}, sel)
    assert got in {LIVE_A, LIVE_B}


def test_the_skip_is_stable_for_one_request() -> None:
    refs = [STALE, LIVE_A, LIVE_B]
    sel = _selector_landing_on(refs, STALE)
    assert _pick(refs, {LIVE_A, LIVE_B}, sel) == _pick(refs, {LIVE_A, LIVE_B}, sel)


def test_a_resolvable_selection_is_unchanged() -> None:
    refs = [STALE, LIVE_A, LIVE_B]
    sel = _selector_landing_on(refs, LIVE_A)
    assert _pick(refs, {LIVE_A, LIVE_B}, sel) == LIVE_A


def test_a_tenant_with_no_resolvable_key_still_fails_closed() -> None:
    """Control: the customer talks only to their own provider; no house fallback."""
    refs = [STALE]
    assert _pick(refs, set(), "any") is None


def test_no_probe_keeps_the_prior_selection() -> None:
    refs = [STALE, LIVE_A, LIVE_B]
    sel = _selector_landing_on(refs, STALE)
    got = _select_pool_secret_ref(
        _Catalog(refs),
        tenant_id=TENANT,
        provider="openrouter",
        overlay_secret_ref=refs[0],
        selector_key=sel,
        now=NOW,
    )
    assert got == STALE


# --- the routing handler wires the check to the lane's secret store -------------


class _TwoTableDb(_Catalog):
    def __init__(self, refs: list[str], overlay_ref: str) -> None:
        super().__init__(refs)
        self._overlay = {
            "tenant_id": TENANT,
            "task_type": "*",
            "backend_id": "byok-openrouter",
            "provider": "openrouter",
            "endpoint_url": "https://openrouter.ai/api/v1/chat/completions",
            "model_name": "qwen/qwen3-coder",
            "secret_ref": overlay_ref,
            "timeout_ms": None,
            "max_tokens": None,
        }

    def query(
        self, table: str, filters: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        if table == TENANT_OVERLAY_TABLE:
            wanted = (filters or {}).get("task_type")
            return [dict(self._overlay)] if wanted == "*" else []
        return super().query(table, filters)


def _handler_route_ref(
    monkeypatch: pytest.MonkeyPatch, missing: set[str], refs: list[str], cid: str
) -> str | None:
    from uuid import UUID

    from omnibase_core.models.delegation.wire import ModelRoutingIntent
    from pydantic import SecretStr

    import omnimarket.nodes.node_delegation_routing_reducer.routing_intent_decider as rid
    from omnimarket.models.secret_store.model_secret_resolution_error import (
        SecretResolutionError,
    )
    from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
        ModelDelegationRequest,
    )

    def _fake(ref: str | None, **_: Any) -> SecretStr:
        if ref in missing:
            raise SecretResolutionError("Failed to resolve secret from Infisical")
        return SecretStr("sk-not-a-real-key")

    monkeypatch.setattr(rid, "resolve_api_key_loop_safe", _fake)
    handler = rid.RoutingIntentDecider(tenant_overlay_db=_TwoTableDb(refs, refs[0]))
    request = ModelDelegationRequest(
        correlation_id=UUID(cid),
        task_type="test",
        prompt="Write a test for a function that adds two numbers.",
        emitted_at=NOW,
        tenant_id=TENANT,
    )
    decision = handler.decide(
        ModelRoutingIntent(payload=request), tenant_served_models=()
    )
    return decision.api_key_ref


@pytest.mark.usefixtures("frontier_unconfigured_bifrost", "stub_provider_quota_reader")
def test_the_routing_handler_skips_a_key_the_lane_store_cannot_resolve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refs = [STALE, LIVE_A, LIVE_B]
    sel = _selector_landing_on(refs, STALE)
    assert _handler_route_ref(monkeypatch, {STALE}, refs, sel) in {LIVE_A, LIVE_B}


@pytest.mark.usefixtures("frontier_unconfigured_bifrost", "stub_provider_quota_reader")
def test_the_routing_handler_fails_closed_when_no_key_resolves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refs = [STALE]
    from omnimarket.handlers.routing.customer_key_terminus import (
        CustomerKeyRefusedError,
    )

    with pytest.raises(CustomerKeyRefusedError):
        _handler_route_ref(
            monkeypatch, {STALE}, refs, "00000001-0000-4000-8000-000000000000"
        )


# --- the check reads the deployed store's own not-found error ---------------------


def _probe_with(monkeypatch: pytest.MonkeyPatch, exc: Exception) -> bool:
    import omnimarket.nodes.node_delegation_routing_reducer.routing_intent_decider as rid

    def _raise(ref: str | None, **_: Any) -> None:
        raise exc

    monkeypatch.setattr(rid, "resolve_api_key_loop_safe", _raise)
    return rid._tenant_key_secret_resolves(STALE)


class SecretResolutionError(RuntimeError):
    """Same name as the infra runtime's class, which the market does not import."""


def test_the_deployed_stores_not_found_error_reads_as_unresolved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The recorded dev error: the infra class, with the not-found code."""
    recorded = SecretResolutionError(
        "[ONEX_CORE_085_RESOURCE_NOT_FOUND] Failed to resolve secret from Infisical "
        "(SecretResolutionError)"
    )
    assert _probe_with(monkeypatch, recorded) is False


def test_an_unreadable_store_keeps_the_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """Control: an outage is not a missing secret, so the pool is never emptied."""
    assert _probe_with(monkeypatch, ConnectionError("store unreachable")) is True
    assert (
        _probe_with(
            monkeypatch,
            SecretResolutionError("[ONEX_CORE_086_CONNECTION] store unreachable"),
        )
        is True
    )


def test_the_skip_log_names_counts_never_a_key_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The skip warning carries no pool key reference (CodeQL clear-text-logging)."""
    refs = sorted([STALE, LIVE_A, LIVE_B])
    selector = _selector_landing_on(refs, STALE)
    with caplog.at_level("WARNING"):
        chosen = _pick(refs, {LIVE_A, LIVE_B}, selector)
    assert chosen in {LIVE_A, LIVE_B}
    assert caplog.records, "the skip must still be logged"
    text = "\n".join(r.getMessage() for r in caplog.records)
    for ref in refs:
        assert ref not in text
    assert "skipped 1 key" in text


def test_the_no_resolvable_key_log_carries_no_key_reference(
    caplog: pytest.LogCaptureFixture,
) -> None:
    refs = sorted([STALE, LIVE_A])
    with caplog.at_level("WARNING"):
        assert _pick(refs, set(), "any-selector") is None
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "no key with a resolvable" in text
    for ref in refs:
        assert ref not in text
