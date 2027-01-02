# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The developer's rule limiting delegation to local or free models (OMN-21267).

``onex models only local`` (or ``free``) records one rule beside the local
store; ``onex models only --clear`` removes it. With a rule set, a delegation on
this machine skips every model outside it before any attempt and names the
skip; when the rule leaves no model, the run is refused before any provider
call. With no rule, routing is what it was.

A local model is one the developer runs: a model ``onex models add local``
declared by URL, a keyless rung of the local tier, or a keyless backend whose
resolved tier configs/delegation_model_scope.v1.yaml lists as local (a named
connection has no ladder entry, only its resolved tier). A free model is
a local one, or one the provider catalogue declares free: a plan billed as a
free tier, a model the catalogue tags ``free`` (an OpenRouter ``:free`` id), or
a model whose declared price is zero. Anything else counts as paid, and so does
each of these once the provider's own kept list states a price above zero
(OMN-26688 AC20).

The record itself is in ``model_scope_record`` (OMN-26620 AC220).
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Final

import yaml
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.handlers.model_catalog import listed_as_paid
from omnimarket.handlers.model_scope_record import (
    MODEL_SCOPE_RULES,
    SCOPE_RECORD,
    ModelScopeRule,
    clear_model_scope,
    model_scope_path,
    read_model_scope,
    write_model_scope,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_declared_price_per_1m,
    resolve_byok_backend_by_id,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.routing.local_byok_route import is_local_url_backend
from omnimarket.handlers.task_context import STAYS, TaskContext, server_in
from omnimarket.inference.delegation_config_provenance import resolve_path_config

#: The code a run refused by the rule carries.
MODEL_SCOPE_REFUSAL_CODE: Final = "MODEL_SCOPE_LEAVES_NO_MODEL"
#: The deployment pin that replaces the packaged list of local tiers.
MODEL_SCOPE_CONFIG_PATH_ENV_KEY: Final = "DELEGATION_MODEL_SCOPE_CONFIG_PATH"
MODEL_SCOPE_CONFIG_PACKAGED_DEFAULT_PATH: Final = (
    Path(__file__).parent.parent / "configs" / "delegation_model_scope.v1.yaml"
)
_MODEL_SCOPE_CONFIG_SCHEMA: Final = "delegation_model_scope.v1"
_RULE_TEXT: Final[dict[str, str]] = {
    "local": "local models only",
    "free": "free models only",
}


class DelegationModelScopeRefusedError(ProtocolConfigurationError):
    """The developer's rule left no model to try; no provider was called."""


def model_scope_text(rule: ModelScopeRule) -> str:
    """The rule as ``onex models list`` and a skip reason say it."""
    return _RULE_TEXT[rule]


def local_scope_tiers() -> frozenset[str]:
    """The resolved tiers that count as local, from configuration.

    Read on every call, so a deployment's pin applies without a restart. A file
    that cannot be read, is not this schema or does not list tier names refuses.
    """
    path, _provenance = resolve_path_config(
        MODEL_SCOPE_CONFIG_PATH_ENV_KEY, MODEL_SCOPE_CONFIG_PACKAGED_DEFAULT_PATH
    )
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ProtocolConfigurationError(
            f"model-scope config {path} cannot be read: {exc}"
        ) from exc
    if not isinstance(data, dict) or data.get("schema") != _MODEL_SCOPE_CONFIG_SCHEMA:
        raise ProtocolConfigurationError(
            f"model-scope config {path} is not {_MODEL_SCOPE_CONFIG_SCHEMA}"
        )
    listed = data.get("local_tiers")
    if not isinstance(listed, list) or not all(
        isinstance(name, str) and name for name in listed
    ):
        raise ProtocolConfigurationError(
            f"model-scope config {path} must list local_tiers as tier names"
        )
    return frozenset(listed)


def is_local_model(
    backend: ModelResolvedDelegationBackend, *, is_local_rung: Callable[[str], bool]
) -> bool:
    """A model the developer runs: declared by URL, or keyless and local by tier.

    Keyless and local by tier means a rung of the ladder's local tier, or a
    backend whose resolved tier the model-scope config lists as local. A backend
    with a key is never local.
    """
    if is_local_url_backend(backend.backend_id):
        return True
    keyless = backend.secret_ref is None and backend.api_key_env is None
    return keyless and (
        backend.tier in local_scope_tiers() or is_local_rung(backend.backend_id)
    )


def is_free_model(
    backend: ModelResolvedDelegationBackend, *, is_local_rung: Callable[[str], bool]
) -> bool:
    """A local model, or one the provider catalogue declares free and whose
    provider's own kept list states no price above zero."""
    if is_local_model(backend, is_local_rung=is_local_rung):
        return True
    row = resolve_byok_backend_by_id(backend.backend_id)
    if row is None or listed_as_paid(row.provider, backend.model_id):
        return False
    if row.limit_model.billing == "free_tier":
        return True
    if any(
        "free" in preference.tags
        and preference.generation_of(backend.model_id) is not None
        for preference in row.model_preference
    ):
        return True
    return byok_declared_price_per_1m(row.endpoint_url, backend.model_id) == (
        Decimal(0),
        Decimal(0),
    )


def model_scope_skip_reason(
    backend: ModelResolvedDelegationBackend,
    rule: ModelScopeRule | None,
    *,
    is_local_rung: Callable[[str], bool],
) -> str | None:
    """Why ``backend`` is skipped under ``rule``, or ``None`` when it may be tried."""
    if rule is None:
        return None
    allowed = (
        is_local_model(backend, is_local_rung=is_local_rung)
        if rule == "local"
        else is_free_model(backend, is_local_rung=is_local_rung)
    )
    if allowed:
        return None
    kind = "not a local model" if rule == "local" else "not a free model"
    return (
        f"model skipped before dispatch: {backend.model_id} on "
        f"{backend.backend_id} is {kind}, and your rule is "
        f"{model_scope_text(rule)} (onex models only --clear removes it)"
    )


def earlier_answers_skip_reason(
    backend: ModelResolvedDelegationBackend,
    context: TaskContext,
    *,
    is_local_rung: Callable[[str], bool],
) -> str | None:
    """Why ``backend`` is not asked a follow-up, or ``None`` when it may be.

    The answers before it go to a model the developer runs, or back to the server that
    gave all of them. No other provider gets what it was not asked before
    (OMN-26620 AC201)."""
    if (
        not context.earlier
        or (
            context.answered_at
            and server_in(backend.endpoint_ref) == context.answered_at
        )
        or is_local_model(backend, is_local_rung=is_local_rung)
    ):
        return None
    return (
        f"{STAYS}: {backend.model_id} on {backend.backend_id} did not give the "
        "answers before this task"
    )


def model_scope_refusal(
    rule: ModelScopeRule, skips: list[dict[str, object]]
) -> DelegationModelScopeRefusedError:
    """The named refusal for a run whose rule left no model to try."""
    skipped = ", ".join(f"{s['model_id']} on {s['backend_id']}" for s in skips)
    return DelegationModelScopeRefusedError(
        f"{MODEL_SCOPE_REFUSAL_CODE}: your rule is {model_scope_text(rule)}, and "
        f"no model you set up satisfies it (skipped: {skipped or 'none'}). Add one "
        "that does (onex models add local --url <base url> --model <name>), or "
        "remove the rule with: onex models only --clear"
    )


__all__: list[str] = [
    "MODEL_SCOPE_REFUSAL_CODE",
    "MODEL_SCOPE_RULES",
    "SCOPE_RECORD",
    "DelegationModelScopeRefusedError",
    "ModelScopeRule",
    "clear_model_scope",
    "earlier_answers_skip_reason",
    "is_free_model",
    "is_local_model",
    "model_scope_path",
    "model_scope_refusal",
    "model_scope_skip_reason",
    "model_scope_text",
    "read_model_scope",
    "write_model_scope",
]
