# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Store a new key, test it, and put the old one back when it fails (OMN-26620 AC52)."""

from __future__ import annotations

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers import model_key_snapshot
from omnimarket.handlers import openai_compatible_endpoint as endpoints
from omnimarket.handlers.model_add_stop_signals import stops_put_back
from omnimarket.handlers.model_key_words import key_was_kept
from omnimarket.handlers.model_provider_labels import MODEL_LABELS
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_plan,
)
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    HandlerModelSetup,
    ModelSetupRefusedError,
    model_test_bound,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_request import (
    ModelModelSetupRequest,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)


def store_and_test_key(
    provider: str,
    key: str,
    models: tuple[str, ...],
    url: str | None,
    ask_model: model_keys.AskModel | None,
    echo: model_keys.Echo,
) -> ModelModelTestResult:
    """The body of ``add_key`` once its refusals are past: store, test, put back."""
    plan = resolve_local_byok_credential_plan(provider)
    # OMN-21263: a generic endpoint's key is checked and stored with its URL.
    handler = model_keys.model_handler()
    with stops_put_back():
        return _store_and_test(
            provider, key, models, url, ask_model, echo, plan, handler
        )


def _store_and_test(
    provider: str,
    key: str,
    models: tuple[str, ...],
    url: str | None,
    ask_model: model_keys.AskModel | None,
    echo: model_keys.Echo,
    plan: str | None,
    handler: HandlerModelSetup,
) -> ModelModelTestResult:
    """:func:`~omnimarket.handlers.handler_model_keys.add_key`'s store, test and put-back, with stops already caught."""
    store_path = LocalByokCredentialStore().db_path
    kept = False
    before: model_key_snapshot.ModelKeySnapshot | None = None
    try:
        with model_keys.model_membership_lock():
            before = model_key_snapshot.take(provider, handler)
            with endpoints.registering_endpoint(
                provider, url, model_keys.ModelKeyRefusedError
            ):
                for extra in models[1:]:
                    model_keys.check_chosen_model(provider, plan, key, extra, echo)
                model_keys.store_key(
                    f"llm.{provider}.api_key",
                    key,
                    force=True,
                    model_option=models[0] if models else None,
                    ask_model=ask_model,
                    echo=echo,
                    receipt=False,
                )
            if len(models) > 1:
                try:
                    listed = handler.handle(
                        ModelModelSetupRequest(
                            operation="add_models",
                            provider=provider,
                            models=tuple(models[1:]),
                        )
                    )
                except ModelSetupRefusedError as refusal:
                    raise model_keys.ModelKeyRefusedError(
                        f"{refusal}. Nothing was changed."
                    ) from None
                label = MODEL_LABELS[provider]
                echo(
                    f"Your {label} models, first tried first: "
                    f"{', '.join(listed.models)}"
                )
        # A23 fixer f10, item 3: say what is being waited for, and for how long.
        waited = models[0] if models else MODEL_LABELS.get(provider, provider)
        # A23 fixer f14, item 1: the real bound, five minutes for a near server.
        limit = model_test_bound(provider, url or endpoints.stored_base_url(provider))
        echo(f"Waiting for {waited} to answer (up to {limit} s)...")
        (result,) = handler.handle(
            ModelModelSetupRequest(operation="test", provider=provider)
        ).tests
        kept = key_was_kept(result.status)
    finally:
        # Also on a refusal or Ctrl-C part way: nothing untested stays behind.
        if not kept and before is not None:
            with model_keys.model_membership_lock():
                model_key_snapshot.put_back(
                    before,
                    handler,
                    lambda changed: model_keys.fold_credential_events(
                        changed, store_path
                    ),
                )
    if kept:
        echo(f"Saved your {MODEL_LABELS.get(provider, provider)} key.")
    return result
