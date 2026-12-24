# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28206: both gateway doors admit the sign-in issuer's attach token beside the door's own token.

Both ASGI apps are built by their own factories over one caller record, and the attach token is a real RS256 token
verified against a key set served over loopback HTTP. Only the broker is absent.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest
from omnibase_core.container import ModelONEXContainer
from omnibase_infra.runtime.contract_dependency_resolver import (
    ContractDependencyResolver,
)
from pydantic import ValidationError

from omnimarket.handlers.plugin_bus_record_reader import PluginBusRecordReader
from omnimarket.nodes.node_gateway_batch_ingest_effect import asgi as ingest_asgi
from omnimarket.nodes.node_gateway_batch_ingest_effect.overlay import (
    ModelBatchIngestOverlay,
)
from omnimarket.nodes.node_gateway_batch_pull_effect import asgi as pull_asgi
from omnimarket.nodes.node_gateway_batch_pull_effect.overlay import CONTRACT_PATH
from tests.nodes.node_gateway_batch_ingest_effect.fakes import (
    ISSUER,
    T1,
    TOPIC_A,
    FakePublisher,
    batch,
    mint,
    mint_attach,
    other_key,
    other_rsa_key,
    overlay_document,
    post,
    record,
    served_key_set,
    sign_in_claims_document,
)
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    SETTINGS,
    Bus,
    attached_bus,
    plugin_config,
    pull,
)

pytestmark = pytest.mark.unit

# The app factory reads the contract's mount ceiling, so the in-flight bounds are sized over it.
_MOUNTED_LIMITS = {
    "chunk_headroom_bytes": 1048577,
    "max_inflight_bytes": 8 * 1048576,
    "max_authorization_bytes": 4096,
    "max_header_bytes": 4096,
}


@pytest.fixture(scope="module")
def jwks_url() -> Iterator[str]:
    with served_key_set() as url:
        yield url


def _document(jwks_url: str | None) -> dict[str, Any]:
    document = overlay_document(**_MOUNTED_LIMITS)
    if jwks_url is not None:
        document["sign_in_claims"] = sign_in_claims_document(jwks_url)
    return document


@dataclass
class Doors:
    ingest: Any
    publisher: FakePublisher
    pull: Any
    bus: Bus


async def _doors(jwks_url: str | None) -> Doors:
    overlay = ModelBatchIngestOverlay.model_validate(_document(jwks_url))
    publisher = FakePublisher(
        message_max_bytes=overlay.kafka.producer_max_request_bytes
    )
    ingest = ingest_asgi.create_app(overlay=overlay, publisher=publisher)
    bus = await attached_bus()
    container = ModelONEXContainer()
    await PluginBusRecordReader().wire_handlers(plugin_config(container, bus.event_bus))
    dependencies = await ContractDependencyResolver(container).resolve_from_path(
        CONTRACT_PATH
    )
    pulling = pull_asgi.create_app(
        dependencies, settings=SETTINGS, caller_rules=overlay
    )
    return Doors(ingest, publisher, pulling, bus)


async def _send(doors: Doors, bearer: str) -> Any:
    """One record through the ingest door under this bearer."""
    credential = {"token": bearer}
    return await post(doors.ingest, batch(record()), **credential)


@pytest.mark.parametrize("credential", ["attach-token", "door-token"])
async def test_both_doors_admit_the_token_for_the_tenant_it_names(
    jwks_url: str, credential: str
) -> None:
    doors = await _doors(jwks_url)
    bearer = mint_attach() if credential == "attach-token" else mint()
    await doors.bus.send(T1, b'{"n":1}', to="edge-1")

    sent = await _send(doors, bearer)
    pulled = await pull(doors.pull, bearer=bearer, wait=0)

    assert (sent.status, sent.body) == (202, {"published": 1})
    assert [c.topic for c in doors.publisher.calls] == ["tenant-a." + TOPIC_A]
    assert dict(doors.publisher.calls[0].headers)["onex-tenant-id"] == T1.encode()
    assert pulled.status == 200
    assert pulled.values == [b'{"n":1}']


def _refused_tokens() -> dict[str, tuple[Any, str]]:
    return {
        "another-issuer": (
            lambda: mint_attach(issuer="https://elsewhere.example.invalid"),
            "token-issuer",
        ),
        "another-audience": (
            lambda: mint_attach(audience="someone-else"),
            "token-audience",
        ),
        "wrong-signature": (
            lambda: mint_attach(key=other_rsa_key()),
            "token-signature",
        ),
        "past-expiry": (lambda: mint_attach(iat_ago=600), "token-expired"),
        "too-long-lived": (lambda: mint_attach(lifetime=3600), "token-lifetime"),
        "not-a-token": (lambda: "not-a-token", "token-malformed"),
        "door-issuer-wrong-signature": (
            lambda: mint(key=other_key()),
            "token-signature",
        ),
        "door-token-past-expiry": (lambda: mint(exp_in=-60), "token-expired"),
        "door-token-another-audience": (
            lambda: mint(audience="someone-else", issuer=ISSUER),
            "token-audience",
        ),
    }


@pytest.mark.parametrize("case", sorted(_refused_tokens()))
async def test_both_doors_refuse_with_a_named_reason(jwks_url: str, case: str) -> None:
    make, reason = _refused_tokens()[case]
    doors = await _doors(jwks_url)
    bearer = make()

    sent = await _send(doors, bearer)
    pulled = await pull(doors.pull, bearer=bearer, wait=0)

    assert (sent.status, sent.body) == (401, {"error": reason})
    assert (pulled.status, pulled.body) == (401, {"error": reason})
    assert doors.publisher.calls == []


async def test_a_record_with_no_sign_in_issuer_behaves_as_before() -> None:
    doors = await _doors(None)

    refused = await _send(doors, mint_attach())
    refused_pull = await pull(doors.pull, bearer=mint_attach(), wait=0)
    admitted = await _send(doors, mint())

    assert (refused.status, refused.body) == (401, {"error": "token-unknown-kid"})
    assert (refused_pull.status, refused_pull.body) == (
        401,
        {"error": "token-unknown-kid"},
    )
    assert admitted.status == 202


def test_a_second_verifier_with_the_first_ones_issuer_is_refused_at_load(
    jwks_url: str,
) -> None:
    document = _document(jwks_url)
    document["sign_in_claims"]["issuer"] = ISSUER
    with pytest.raises(ValidationError, match="sign_in_claims repeats the issuer"):
        ModelBatchIngestOverlay.model_validate(document)
