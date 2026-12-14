# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The chain-routed checks act through the keyless chain tenant, so the gateway walks the responder chain (OMN-23172).

A tenant that holds its own provider key is served by that key's provider, never by the chain: a chain-routed check run as
that tenant reads ``serving_tier_is_chain_pick`` red whenever the chain picks local. The gateway row therefore names a second,
keyless tenant (``chain_tenant_slug`` and ``chain_secret_name``) and the probe acts through it for the chain-routed checks.
Known good: the keyed client is served by openrouter, the chain client by local, and the check passes. Known bad: with no
chain client the same keyed gateway runs the check and it fails the serving clause.
"""

from __future__ import annotations

from typing import Any

import pytest
from _gateway_fake import FakeClock, FakeGateway
from pydantic import ValidationError

from omnimarket.handlers.routing.delegation_check_responder_chain import (
    ModelResponderReading,
)
from omnimarket.models.overlay_documents.model_delegation_check_gateway_overlay import (
    ModelDelegationCheckGatewayOverlay,
)
from omnimarket.models.overlay_documents.model_delegation_check_responders_overlay import (
    ModelDelegationCheckResponder,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_delegation_check import (
    AbsentCustomerMachine,
    InMemoryCheckPublisher,
    InMemoryResponderReader,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_gateway import (
    HttpGatewayCaller,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.gateway_checks import (
    GatewayRunSettings,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.handler_delegation_check_probe import (
    HandlerDelegationCheckProbe,
    contract_topics,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    CheckId,
    EnumCheckVerdict,
    ModelDelegationCheckRequest,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_gateway_check import (
    ModelGatewayObservation,
)

BASE = "http://127.0.0.12:8000"
CHAIN = (
    ModelDelegationCheckResponder(tier="local", base_url=BASE),
    ModelDelegationCheckResponder(tier="openrouter"),
)
_CLOCK = FakeClock()
SERVING = "serving_tier_is_chain_pick"


def _keyed_gateway() -> FakeGateway:
    """The keyed tenant: its own OpenRouter key serves every run, whatever the chain picks."""
    gateway = FakeGateway(tenant="keyed-tenant")
    answer = gateway._answer

    def replace(
        method: str, path: str, auth: str, body: Any
    ) -> ModelGatewayObservation | None:
        observed = answer(method, path, auth, body)
        if (
            "/receipt" in path
            and observed.status == 200
            and isinstance(observed.body, dict)
            and observed.body.get("provider") is not None
        ):
            return ModelGatewayObservation(
                status=200, body={**observed.body, "provider": "openrouter"}
            )
        return None

    gateway.override = replace
    return gateway


def _run(check: CheckId, *, chain_gateway: FakeGateway | None) -> Any:
    handler = HandlerDelegationCheckProbe(
        responders=CHAIN,
        reader=InMemoryResponderReader(
            {
                BASE: ModelResponderReading(
                    base_url=BASE, answered=True, served_model="m", n_ctx=4096
                )
            }
        ),
        machine=AbsentCustomerMachine("none"),
        publisher=InMemoryCheckPublisher(),
        topic=contract_topics()[0],
        gateway=_keyed_gateway(),
        chain_gateway=chain_gateway,
        gateway_settings=GatewayRunSettings(run_budget_s=5.0, poll_interval_s=0.0),
        sleep=_CLOCK.sleep,
        monotonic=_CLOCK.monotonic,
    )
    return handler.handle(
        ModelDelegationCheckRequest(correlation_id="t", check_id=check)
    )


@pytest.mark.parametrize("check", ["C15", "C16", "C28", "C30"])
def test_known_good_chain_routed_check_acts_through_the_keyless_tenant(
    check: CheckId,
) -> None:
    chain_gateway = FakeGateway(tenant="keyless-chain-tenant")
    result = _run(check, chain_gateway=chain_gateway)
    assert {c.name: c.ok for c in result.clauses}[SERVING] is True
    assert result.verdict is EnumCheckVerdict.PASS
    assert any(auth == "tenant" for _m, _p, auth in chain_gateway.calls)


@pytest.mark.parametrize("check", ["C15", "C16", "C28", "C30"])
def test_known_bad_chain_routed_check_through_the_keyed_tenant_fails(
    check: CheckId,
) -> None:
    result = _run(check, chain_gateway=None)
    assert result.verdict is EnumCheckVerdict.FAIL
    assert {c.name for c in result.clauses if not c.ok} == {SERVING}


def test_the_own_key_check_stays_on_the_keyed_tenant() -> None:
    chain_gateway = FakeGateway(tenant="keyless-chain-tenant")
    _run("C29", chain_gateway=chain_gateway)
    assert chain_gateway.calls == []


def _row(**extra: Any) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "gateway_url": "http://gateway.test.example:4100",
        "tenant_slug": "keyed-tenant",
        "credential_kind": "api_key",
        **extra,
    }


def test_the_row_names_the_chain_tenant_whole_or_not_at_all() -> None:
    row = ModelDelegationCheckGatewayOverlay.model_validate(
        _row(chain_tenant_slug="keyless", chain_secret_name="chain-token")
    )
    assert (row.chain_tenant_slug, row.chain_secret_name) == ("keyless", "chain-token")
    assert (
        ModelDelegationCheckGatewayOverlay.model_validate(_row()).chain_tenant_slug
        is None
    )
    with pytest.raises(ValidationError):
        ModelDelegationCheckGatewayOverlay.model_validate(
            _row(chain_tenant_slug="keyless")
        )


def test_the_caller_acts_as_the_chain_tenant_when_one_is_named() -> None:
    row = ModelDelegationCheckGatewayOverlay.model_validate(_row())

    class _Token:
        def token(self, tenant_slug: str) -> str:
            return "x"

    caller = HttpGatewayCaller(row, _Token(), 1.0, tenant_slug="keyless")
    assert caller.tenant_slug == "keyless"
    assert HttpGatewayCaller(row, _Token(), 1.0).tenant_slug == "keyed-tenant"
