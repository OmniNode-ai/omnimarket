# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17427: a tenant that signed up reaches its own tenant topic from its token alone, with no registry row written."""

from __future__ import annotations

import copy
import time
from typing import Any

import jwt
import pytest

from omnimarket.nodes.node_gateway_batch_ingest_effect.asgi import (
    BatchIngestApp,
    OverlayBindings,
    claims_for,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_issuer_jwks import (
    IssuerJwksClaims,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.claims_jwks import LabJwksClaims
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.protocols.protocol_tenant_claims import (
    ClaimsRefusedError,
)
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    _PRIVATE,
    MOUNT_CEILING,
    PREFIX,
    TOPIC_A,
    FakePublisher,
    batch,
    make_app,
    mint,
    other_key,
    overlay_document,
    post,
    record,
)

SIGNED_UP_ID = "33333333-3333-4333-8333-333333333333"
ISSUER_URL = "https://auth.example.invalid/realms/dev"


def _no_registry_document() -> dict[str, Any]:
    document = copy.deepcopy(overlay_document())
    del document["tenants"]
    return document


def _issuer_document() -> dict[str, Any]:
    document = _no_registry_document()
    document["claims"] = {
        "verifier": "issuer-jwks",
        "jwks_url": ISSUER_URL + "/protocol/openid-connect/certs",
        "issuer": ISSUER_URL,
        "audience": "gateway-attach",
        "algorithms": ["ES256"],
        "tenant_id_claim": "tenant_id",
        "tenant_slug_claim": "tenant_slug",
        "jwks_cache_seconds": 300,
        "leeway_seconds": 5,
        "max_lifetime_seconds": 3600,
    }
    return document


class _Keys:
    """The trusted issuer's published key, handed back whatever key signed the token."""

    def signing_key_for(self, token: str) -> Any:
        return _PRIVATE.public_key()


def test_overlay_loads_with_no_tenant_registry() -> None:
    overlay = ModelBatchIngestOverlay.model_validate(_no_registry_document())
    assert overlay.tenants == ()


async def test_signed_up_tenant_with_no_registry_row_publishes_on_its_own_topic() -> (
    None
):
    overlay = ModelBatchIngestOverlay.model_validate(_no_registry_document())
    app, publisher = make_app(overlay)
    token = mint(tenant_id=SIGNED_UP_ID, slug="newcomer")
    result = await post(app, batch(record()), token=token)
    assert (result.status, result.body) == (202, {"published": 1})
    assert [c.topic for c in publisher.calls] == ["tenant-newcomer." + TOPIC_A]


async def test_unregistered_tenant_cannot_take_a_slug_a_registered_tenant_holds() -> (
    None
):
    app, publisher = make_app()
    result = await post(
        app, batch(record()), token=mint(tenant_id=SIGNED_UP_ID, slug="a")
    )
    assert (result.status, result.body["error"]) == (403, "tenant-binding-mismatch")
    assert publisher.calls == []


async def test_issuer_verifier_names_the_tenant_from_the_callers_own_token() -> None:
    overlay = ModelBatchIngestOverlay.model_validate(_issuer_document())
    publisher = FakePublisher(
        message_max_bytes=overlay.kafka.producer_max_request_bytes
    )
    app = BatchIngestApp(
        overlay=overlay,
        claims=IssuerJwksClaims(overlay.claims, _Keys()),
        bindings=OverlayBindings(overlay),
        publisher=publisher,
        path_prefix=PREFIX,
        mount_max_body_bytes=MOUNT_CEILING,
    )
    token = mint(tenant_id=SIGNED_UP_ID, slug="newcomer", issuer=ISSUER_URL)
    result = await post(app, batch(record()), token=token)
    assert (result.status, result.body) == (202, {"published": 1})
    assert [c.topic for c in publisher.calls] == ["tenant-newcomer." + TOPIC_A]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"issuer": "https://elsewhere.invalid"}, "token-issuer"),
        ({"audience": "someone-else"}, "token-audience"),
        ({"exp_in": -60}, "token-expired"),
        ({"key": other_key()}, "token-signature"),
    ],
)
def test_issuer_verifier_refuses_what_it_does_not_trust(
    kwargs: dict[str, Any], reason: str
) -> None:
    overlay = ModelBatchIngestOverlay.model_validate(_issuer_document())
    verifier = IssuerJwksClaims(overlay.claims, _Keys())
    base: dict[str, Any] = {
        "issuer": ISSUER_URL,
        "tenant_id": SIGNED_UP_ID,
        "slug": "newcomer",
    }
    base.update(kwargs)
    with pytest.raises(ClaimsRefusedError) as raised:
        verifier.verify(mint(**base))
    assert raised.value.reason == reason


def test_issuer_verifier_refuses_a_token_without_tenant_claims() -> None:
    overlay = ModelBatchIngestOverlay.model_validate(_issuer_document())
    verifier = IssuerJwksClaims(overlay.claims, _Keys())
    now = int(time.time())
    bare = jwt.encode(
        {
            "iss": ISSUER_URL,
            "aud": "gateway-attach",
            "sub": "u",
            "iat": now,
            "exp": now + 60,
        },
        _PRIVATE,
        algorithm="ES256",
    )
    with pytest.raises(ClaimsRefusedError) as raised:
        verifier.verify(bare)
    assert raised.value.reason == "token-claims-missing"


def test_the_overlay_names_the_verifier_that_is_built() -> None:
    issuer = ModelBatchIngestOverlay.model_validate(_issuer_document())
    lab = ModelBatchIngestOverlay.model_validate(_no_registry_document())
    assert isinstance(claims_for(issuer.claims), IssuerJwksClaims)
    assert isinstance(claims_for(lab.claims), LabJwksClaims)
