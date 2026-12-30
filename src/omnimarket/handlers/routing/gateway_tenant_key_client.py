# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A signed-in customer's key registration, sent to the gateway over HTTPS (OMN-26731).

``onex secret register-tenant-key`` used to publish on the message service, which
a customer does not have. When the CLI is signed in to a gateway (the stored
dashboard API key ``onex cloud login`` writes) the key and the chosen models go
to ``POST /v1/tenants/me/inference-credentials``, the route the web page saves a
key with (onex-api). It writes them under the tenant UUID the sign-in resolves to
and retires the tenant's earlier key of that provider. This module is the client
side of that one call; the transport is injected so a stand-in and a real gateway
run the same command.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import click
import httpx
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)
from pydantic import SecretStr, ValidationError

from omnimarket.handlers import cli_failure
from omnimarket.handlers.routing.byok_provider_backends import (
    ByokPlanNotPermittedError,
)
from omnimarket.handlers.routing.central_tenant_key_store import (
    CentralStoreRefusedError,
)
from omnimarket.nodes.node_inference_credentials.handlers.http_dependencies import (
    load_routes,
)
from omnimarket.projection.credential_publisher import (
    CredentialKeyRefusedError,
    CredentialPlanUndeterminedError,
    CredentialStoreError,
)

_API_KEY_HEADER = "x-api-key"
_TIMEOUT_SECONDS = 60.0
#: Reads the answer, or the error in its place, from an address to a key.
ReadAnswer = Callable[[httpx.Response | httpx.HTTPError, str, str], dict[str, Any]]


class GatewayKeyRegistrationError(Exception):
    """The gateway refused or could not take the key. Carries no value."""


def load_signed_in_gateway(
    onex_home: Path | None = None,
) -> tuple[str, SecretStr] | None:
    """The stored gateway origin and API key, or ``None`` when not signed in."""
    store = StoreGatewayCredential(onex_home=onex_home or Path.home() / ".onex")
    try:
        credential = store.load_read_credential()
    except ModelOnexError:
        return None
    if not isinstance(credential, ModelGatewayApiKeyCredential):
        return None
    return credential.base_url, credential.api_key


@contextmanager
def refusals_as_click_messages() -> Iterator[None]:
    """Show a key registration's typed refusals as one-line CLI errors."""
    try:
        yield
    except ValidationError as exc:
        # Pydantic input dumps can contain caller data. Surface only the
        # catalogue/field refusal messages, with no request representation.
        message = "; ".join(
            error["msg"] for error in exc.errors(include_input=False, include_url=False)
        )
        raise click.ClickException(message) from exc
    except CredentialStoreError as exc:
        # The store's text names its settings and an exception type: kept for support only.
        cli_failure.fail(
            "cli_failed_try_doctor",
            command="onex secret register-tenant-key",
            detail=str(exc),
        )
    except (
        CredentialPlanUndeterminedError,
        # OMN-20991: a key the provider refuses is a typed refusal, not a
        # traceback. Its message names the provider's own words, never the key.
        CredentialKeyRefusedError,
        ByokPlanNotPermittedError,
        GatewayKeyRegistrationError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc
    except CentralStoreRefusedError as exc:
        raise click.ClickException(
            f"{exc}. Nothing was stored and nothing was published."
        ) from exc


def signed_in_gateway() -> tuple[str, SecretStr, Any] | None:
    """The gateway this CLI is signed in to (origin, key, transport), else ``None``.

    The transport is ``None`` in production (the client opens its own); tests
    inject one so a fake gateway and the dev gateway run the same command.
    """
    signed = load_signed_in_gateway()
    return None if signed is None else (signed[0], signed[1], None)


def parse_expires(expires: str | None) -> datetime | None:
    """``--expires YYYY-MM-DD`` as midnight UTC that day, or a refusal.

    Read before the key, so a typo costs nothing: the value is never read from
    stdin and nothing is stored.
    """
    if expires is None:
        return None
    try:
        day = date.fromisoformat(expires.strip())
    except ValueError as exc:
        raise click.ClickException(
            f"--expires {expires!r} is not a date in the form YYYY-MM-DD; "
            "nothing was stored."
        ) from exc
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def register_signed_in(
    signed_in: tuple[str, SecretStr, Any],
    value: str,
    read_answer: ReadAnswer,
    *,
    provider: str,
    name: str | None,
    model_option: tuple[str, ...],
    plan: str | None,
    expected_version: int | None,
    expires_at: datetime | None,
    workspace_id: str | None,
    base_url: str | None,
    connection_id: str | None,
) -> str:
    """Register through the signed-in gateway; the non-secret view as JSON text."""
    view = register_through_gateway(
        base_url=signed_in[0],
        api_key=signed_in[1],
        http_client=signed_in[2],
        read_answer=read_answer,
        value=value,
        provider=provider,
        name=name if name is not None else provider,
        models=list(model_option) if model_option else None,
        plan=plan,
        expected_version=expected_version,
        expires_at=expires_at,
        workspace_id=workspace_id,
        base_url_override=base_url,
        connection_id=connection_id,
    )
    return json.dumps(view)


def register_through_gateway(
    *,
    base_url: str,
    api_key: SecretStr,
    value: str,
    provider: str,
    name: str,
    models: list[str] | None,
    plan: str | None = None,
    expected_version: int | None = None,
    expires_at: datetime | None = None,
    workspace_id: str | None = None,
    base_url_override: str | None = None,
    connection_id: str | None = None,
    http_client: httpx.Client | None = None,
    read_answer: ReadAnswer,
) -> dict[str, Any]:
    """Send the key and models to the gateway and return its non-secret view."""
    payload: dict[str, Any] = {
        "provider": provider,
        "name": name,
        "key_value": value,
        "models": models,
        "plan": plan,
        "expected_version": expected_version,
        "expires_at": expires_at.isoformat() if expires_at is not None else None,
        "workspace_id": workspace_id,
        "base_url": base_url_override,
        "connection_id": connection_id,
    }
    body = {k: v for k, v in payload.items() if v is not None}
    # The runtime declares the same route that onex-api serves.
    path = next(route.path for route in load_routes() if route.operation == "create")
    owns_client = http_client is None
    # The customer's CLI calling the gateway over HTTPS has no bus-mediated
    # transport: this is the one call that opens the socket, injectable for tests.
    client = http_client or httpx.Client(  # no-contract-check: the seam
        timeout=_TIMEOUT_SECONDS
    )
    answer: httpx.Response | httpx.HTTPError
    try:
        answer = client.post(
            f"{base_url.rstrip('/')}{path}",
            json=body,
            headers={_API_KEY_HEADER: api_key.get_secret_value()},
        )
    except httpx.HTTPError as exc:
        answer = exc
    finally:
        if owns_client:
            client.close()
    return read_answer(answer, base_url, value)


__all__: list[str] = [
    "GatewayKeyRegistrationError",
    "load_signed_in_gateway",
    "parse_expires",
    "refusals_as_click_messages",
    "register_signed_in",
    "register_through_gateway",
    "signed_in_gateway",
]
