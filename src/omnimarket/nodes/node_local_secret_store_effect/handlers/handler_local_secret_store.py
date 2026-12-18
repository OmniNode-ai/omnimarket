# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store or delete a local secret, and return the credential events for it.

``onex secret set`` used to store a provider key and tell nothing else, so no
Credentials page could list it. This effect stores the key exactly as before
(the local store holds the value; the delegate path reads it there) and returns
the metadata events the local runtime folds into ``tenant_inference_credentials``:

* a provider key (``llm.<provider>.<field>`` for a catalogue provider) is also
  registered under a freshly minted route ref, ``cred_localinstall_<provider>_<uuid>``.
  That ref is the credential generation id: each set mints a new one, so a
  delete then set of one ref name is a second row, never a resurrected one.
  The set returns ``credential-registered`` for it, with the key's fingerprint
  prefix (``sha256(value)[:8]``) and the set time, and, when it replaces an
  earlier route key for the provider, ``credential-revoked`` for that one first;
* a delete of a provider key returns ``credential-revoked`` for the live route ref;
* any other secret is stored or deleted with no event: it is not a provider key.

Every event is stamped with this install's tenant identity, resolved the way the
local delegate path resolves it, because tenant-credentials.v1 is tenant-scoped
and the Credentials page reads it as that tenant.

No event, result, refusal or log line carries the value.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.handlers import openai_compatible_endpoint as endpoints
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.local_byok_route import house_provider_slug
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialError,
    LocalByokCredentialStore,
    register_local_byok_credential,
    resolve_local_byok_credential_ref,
    revoke_local_byok_credential,
    set_local_byok_credential_models,
)
from omnimarket.local_deployment.tenant_identity import (
    resolve_or_mint_local_deployment_tenant_id,
)
from omnimarket.models.model_provider_name import RETIRED_PROVIDERS
from omnimarket.nodes.node_local_secret_store_effect.models.model_local_secret_request import (
    ModelLocalSecretRequest,
)
from omnimarket.nodes.node_local_secret_store_effect.models.model_local_secret_result import (
    ModelLocalSecretResult,
)
from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
    machine_store_declared,
    node_reference_for,
)
from omnimarket.projection.credential_publisher import (
    ModelCredentialRegisteredEvent,
    ModelCredentialRevokedEvent,
)


class LocalSecretStoreRefusedError(Exception):
    """A request the store refuses. Its text names the reference, never the value."""


def offered_provider(secret_ref: str) -> str | None:
    """The BYOK provider a declared ``llm.<provider>.<field>`` ref names, if offered.

    A declared reference is what tier selection resolves, but the route a
    customer's work may run on carries a tenant-shaped reference, so a provider
    key is also registered under one (OMN-19205). ``None`` for a minted reference
    (already the customer's) and for a provider the catalogue does not offer.
    """
    slug = house_provider_slug(secret_ref)
    if slug is None or resolve_byok_provider_backend(slug) is None:
        return None
    return slug


def _require_base_url_fits(provider: str | None, base_url: str | None) -> None:
    """A generic endpoint's key comes with its URL, and no other key does (OMN-21263).

    Refused before anything is stored: a generic key stored with no URL would
    route nowhere, and a URL on a catalogue key would be ignored.
    """
    generic = endpoints.is_generic(provider)
    if generic and not base_url:
        raise LocalSecretStoreRefusedError(
            f"a {provider} key is stored with the endpoint it is for: run onex "
            f"models add {provider} --url <base url> --model <id>. Nothing was "
            "stored."
        )
    if base_url and not generic:
        raise LocalSecretStoreRefusedError(
            "a base URL is stored only with a generic OpenAI-compatible key. "
            "Nothing was stored."
        )


def fingerprint_prefix(value: str) -> str:
    """The first 8 hex characters of sha256(value): tells keys apart, cannot recover one."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def _utc_now() -> datetime:
    return datetime.now(UTC)


class HandlerLocalSecretStore:
    """Writes or deletes one secret in the local store and returns its events."""

    def __init__(self, *, now: Callable[[], datetime] = _utc_now) -> None:
        self._now = now

    def handle(self, request: ModelLocalSecretRequest) -> ModelLocalSecretResult:
        if request.operation == "set" and machine_store_declared():
            raise LocalSecretStoreRefusedError(
                "This machine reads keys from its declared secret store, so "
                f"{request.secret_ref} is not stored on it. Put the value in the store "
                f"(store reference {node_reference_for(request.secret_ref) or request.secret_ref}). "
                "Nothing was stored."
            )
        if request.operation == "set":
            return self._set(request)
        if request.operation == "set_models":
            return self._set_models(request)
        return self._delete(request)

    def _set_models(self, request: ModelLocalSecretRequest) -> ModelLocalSecretResult:
        ref = request.secret_ref
        provider = offered_provider(ref)
        if provider is None:
            raise LocalSecretStoreRefusedError(
                f"{ref} names no provider key the catalogue offers, so it has no "
                "model list to change."
            )
        store = LocalByokCredentialStore()
        try:
            written = set_local_byok_credential_models(
                provider,
                request.models,
                model_chosen_by=request.model_chosen_by,
                db_path=store.db_path,
            )
        except LocalByokCredentialError as refusal:
            raise LocalSecretStoreRefusedError(str(refusal)) from None
        if not written:
            raise LocalSecretStoreRefusedError(
                f"this machine holds no {provider} key; add one with: "
                f"onex models add {provider}"
            )
        return ModelLocalSecretResult(
            operation="set_models",
            secret_ref=ref,
            provider=provider,
            models=request.models,
        )

    def _set(self, request: ModelLocalSecretRequest) -> ModelLocalSecretResult:
        ref = request.secret_ref
        store = LocalByokCredentialStore()
        if not request.force and asyncio.run(store.get_secret(ref)) is not None:
            raise LocalSecretStoreRefusedError(
                f"{ref} already has a stored value. Pass --force to replace it. "
                "Refusing by default so a re-run of a setup script cannot "
                "silently swap a working credential for a stale one."
            )
        value = request.value.get_secret_value() if request.value is not None else ""
        if not value:
            raise LocalSecretStoreRefusedError(
                f"no value was supplied for {ref}. Pipe the value in, or run this "
                "on a terminal to be prompted for it. The value is never read "
                "from a command-line argument."
            )
        provider = offered_provider(ref)
        base_url = request.base_url or endpoints.registering_base_url()
        _require_base_url_fits(provider, base_url)
        asyncio.run(store.set_secret(ref, value))
        if provider is None:
            return ModelLocalSecretResult(operation="set", secret_ref=ref)

        replaced = resolve_local_byok_credential_ref(provider, db_path=store.db_path)
        route_ref = register_local_byok_credential(
            provider,
            value,
            plan=request.plan,
            model=request.model,
            models=request.models or None,
            model_chosen_by=request.model_chosen_by,
            db_path=store.db_path,
        )
        if base_url:
            endpoints.record_base_url(route_ref, base_url, db_path=store.db_path)
        tenant_id = resolve_or_mint_local_deployment_tenant_id(None)
        events: list[ModelCredentialRevokedEvent | ModelCredentialRegisteredEvent] = []
        if replaced is not None and replaced != route_ref:
            events.append(
                ModelCredentialRevokedEvent(tenant_id=tenant_id, api_key_ref=replaced)
            )
        first_model = request.model or (request.models[0] if request.models else None)
        metadata = {
            key: item
            for key, item in (("plan", request.plan), ("model", first_model))
            if item is not None
        }
        events.append(
            ModelCredentialRegisteredEvent(
                tenant_id=tenant_id,
                provider=provider,
                name=ref,
                api_key_ref=route_ref,
                metadata=metadata,
                fingerprint=fingerprint_prefix(value),
                set_at=self._now(),
            )
        )
        return ModelLocalSecretResult(
            operation="set",
            secret_ref=ref,
            provider=provider,
            route_ref=route_ref,
            events=tuple(events),
        )

    def _delete(self, request: ModelLocalSecretRequest) -> ModelLocalSecretResult:
        ref = request.secret_ref
        store = LocalByokCredentialStore()
        # Retired providers no longer resolve to a backend, but deleting their
        # key must still revoke the registered copy alongside the declared ref.
        slug = house_provider_slug(ref)
        provider = slug if slug in RETIRED_PROVIDERS else offered_provider(ref)
        live = (
            resolve_local_byok_credential_ref(provider, db_path=store.db_path)
            if provider is not None
            else None
        )
        if not asyncio.run(store.delete_secret(ref)):
            raise LocalSecretStoreRefusedError(
                f"this machine holds no value for {ref}; nothing was removed. "
                "Run 'onex secret list' to see what is stored."
            )
        if provider is None:
            return ModelLocalSecretResult(operation="delete", secret_ref=ref)
        withdrawn = revoke_local_byok_credential(provider, db_path=store.db_path) > 0
        events = (
            (
                ModelCredentialRevokedEvent(
                    tenant_id=resolve_or_mint_local_deployment_tenant_id(None),
                    api_key_ref=live,
                ),
            )
            if live is not None
            else ()
        )
        return ModelLocalSecretResult(
            operation="delete",
            secret_ref=ref,
            provider=provider,
            route_withdrawn=withdrawn,
            events=events,
        )


__all__ = [
    "HandlerLocalSecretStore",
    "LocalSecretStoreRefusedError",
    "fingerprint_prefix",
    "offered_provider",
]
