# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A gateway 401 names the origin the CLI tried (OMN-26730).

Four lanes sent a key that is valid on the lab dev gateway to the hosted
dev gateway, which has no row for it, and read the 401 as a revoked key. The
refusal now names the origin it tried and says a key is valid only at the
gateway that minted it.
"""

from __future__ import annotations

import httpx
import pytest
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr

from omnimarket.cloud.transport_cloud_delegation import TransportCloudDelegation
from omnimarket.handlers.routing.gateway_tenant_key_client import (
    GatewayKeyRegistrationError,
    register_through_gateway,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_key_answer import (
    HandlerSetupKeyAnswer,
)

pytestmark = pytest.mark.unit

_ORIGIN = "https://dev.api.omninode.ai"
_KEY = SecretStr("onxk_never_printed")
_MINTED_ONLY_HERE = "valid only at the gateway that minted it"


def _refuse_401(request: httpx.Request) -> httpx.Response:
    return httpx.Response(401, json={"detail": "invalid api key"})


def test_register_401_names_the_origin_and_where_the_key_is_valid() -> None:
    client = httpx.Client(transport=httpx.MockTransport(_refuse_401))
    with pytest.raises(GatewayKeyRegistrationError) as excinfo:
        register_through_gateway(
            base_url=_ORIGIN,
            api_key=_KEY,
            value="sk-or-v1-x",
            provider="openrouter",
            name="openrouter",
            models=None,
            http_client=client,
            read_answer=HandlerSetupKeyAnswer().handle,
        )
    message = str(excinfo.value)
    assert _ORIGIN in message
    assert _MINTED_ONLY_HERE in message
    assert "onxk_never_printed" not in message


def test_delegate_401_names_the_origin_and_where_the_key_is_valid() -> None:
    transport = TransportCloudDelegation(
        base_url=_ORIGIN,
        api_key=_KEY,
        http_client=httpx.Client(transport=httpx.MockTransport(_refuse_401)),
    )
    with pytest.raises(ModelOnexError) as excinfo:
        transport.submit(prompt="p", task_type="summarization", max_tokens=None)
    message = str(excinfo.value)
    assert _ORIGIN in message
    assert _MINTED_ONLY_HERE in message
    assert "onxk_never_printed" not in message


def test_the_dev_proof_overlay_declares_the_gateway_origin_a_key_signs_in_to() -> None:
    from pathlib import Path

    import yaml

    from omnimarket.nodes.node_dev_proof_tenant_token_effect.overlay import (
        ModelDevProofTenantTokenOverlay,
    )

    path = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_dev_proof_tenant_token_effect/overlay.example.yaml"
    )
    overlay = ModelDevProofTenantTokenOverlay.model_validate(
        yaml.safe_load(path.read_text("utf-8"))
    )
    assert overlay.gateway_origin == "https://gateway.example.invalid"
