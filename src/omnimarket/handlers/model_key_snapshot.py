# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Put a provider's key back as it was when a new one fails its test (OMN-26620 AC52).

The pinned test delegation reads the stored key, so a new key is stored, tested,
and taken out again when the test fails. What was there before (a key, its plan,
models, base URL and test results, or nothing) is read first and written back.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import SecretStr

from omnimarket.handlers import openai_compatible_endpoint as endpoints
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_models,
    resolve_local_byok_credential_plan,
    resolve_local_byok_credential_ref,
    resolve_local_byok_model_chooser,
)
from omnimarket.nodes.node_local_secret_store_effect.handlers.handler_local_secret_store import (
    HandlerLocalSecretStore,
)
from omnimarket.nodes.node_local_secret_store_effect.models.model_local_secret_request import (
    ModelLocalSecretRequest,
)
from omnimarket.nodes.node_local_secret_store_effect.models.model_local_secret_result import (
    ModelLocalSecretResult,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
)

Fold = Callable[[ModelLocalSecretResult], None]


@dataclass(frozen=True)
class ModelKeySnapshot:
    """What was stored for one provider before an add. The value is never shown."""

    provider: str
    value: SecretStr | None
    route_ref: str | None
    plan: str | None
    models: tuple[str, ...]
    chooser: str | None
    base_url: str | None
    results: dict[str, object]


def take(provider: str, handler: HandlerModelSetup) -> ModelKeySnapshot:
    value = asyncio.run(
        LocalByokCredentialStore().get_secret(f"llm.{provider}.api_key")
    )
    return ModelKeySnapshot(
        provider=provider,
        value=SecretStr(value) if value is not None else None,
        route_ref=resolve_local_byok_credential_ref(provider),
        plan=resolve_local_byok_credential_plan(provider),
        models=resolve_local_byok_credential_models(provider),
        chooser=resolve_local_byok_model_chooser(provider),
        base_url=endpoints.stored_base_url(provider),
        results=handler.provider_results(provider),
    )


def put_back(before: ModelKeySnapshot, handler: HandlerModelSetup, fold: Fold) -> None:
    ref = f"llm.{before.provider}.api_key"
    store = LocalByokCredentialStore()
    effect = HandlerLocalSecretStore()
    if before.value is not None and before.route_ref is not None:
        fold(
            effect.handle(
                ModelLocalSecretRequest(
                    operation="set",
                    secret_ref=ref,
                    value=before.value,
                    force=True,
                    plan=before.plan,
                    models=before.models,
                    model_chosen_by=before.chooser,
                    base_url=before.base_url,
                )
            )
        )
    else:
        if asyncio.run(store.get_secret(ref)) is not None:
            fold(
                effect.handle(
                    ModelLocalSecretRequest(operation="delete", secret_ref=ref)
                )
            )
        if before.value is not None:  # stored with no route: store it the same way
            asyncio.run(store.set_secret(ref, before.value.get_secret_value()))
    handler.put_provider_results(before.provider, before.results)


__all__: list[str] = ["ModelKeySnapshot", "put_back", "take"]
