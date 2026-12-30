# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An OmniNode API key as a complete sign-in, with no browser (OMN-26044).

The node contract's ``config.sign_in.require_browser_login`` (default false) decides whether a key counts.
Off, this module is how a machine signs in: the key arrives on stdin or in the variable the contract names,
the gateway says which tenant it belongs to, and the key is stored by reference where ``onex cloud delegate``
and ``onex auth login`` already read it. The key is never printed and never taken from argv.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TextIO

from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.gateway_identity_verifier import (
    GatewayIdentityVerifier,
)
from omnibase_infra.gateway.client.gateway_transport_httpx import (
    GatewayTransportHttpx,
)
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)
from pydantic import SecretStr

from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_settings import (
    browser_login_required,
    read_sign_in_settings,
)

__all__ = [
    "BROWSER_REQUIRED",
    "KEY_NOT_CLOUD",
    "api_key_sign_in_present",
    "key_from_environment",
    "key_from_stdin",
    "key_needs_account_words",
    "sign_in_with_api_key",
    "stored_api_key_tenant",
    "verify_with_gateway",
]

BROWSER_REQUIRED = "This install requires a browser sign-in; an API key does not sign you in. Run onex login."

#: OMN-27813: what an API key sign-in does and does not cover. Login, settings and the cloud refusals all say it.
KEY_NOT_CLOUD = "An API key sign-in covers delegation with your key, but cloud mode needs an account sign-in."


def key_needs_account_words(sign_in_command: str) -> str:
    """The one sentence a key-only machine is told: what the key covers and the account sign-in still needed."""
    return f"{KEY_NOT_CLOUD} To add it, run {sign_in_command}."


#: Asks the gateway which tenant a key belongs to: (base_url, key) -> tenant slug.
Verifier = Callable[[str, str], str]


def key_from_environment(environ: Mapping[str, str] | None = None) -> str | None:
    """The API key in the variable the node contract names, or None."""
    seen = os.environ if environ is None else environ
    value = seen.get(read_sign_in_settings().cloud_delegate_api_key_env_var, "")
    return value.strip() or None


def key_from_stdin(stream: TextIO) -> str | None:
    """The key piped on ``stream``, or None when it holds nothing."""
    return stream.read().strip() or None


def api_key_sign_in_present(onex_home: Path | None = None) -> bool:
    """Whether an API key signs this machine in: the contract's variable, or a stored key.

    Always false while the contract requires a browser sign-in. Any trouble reading a stored credential
    is no key, never a crash.
    """
    if browser_login_required():
        return False
    if key_from_environment() is not None:
        return True
    try:
        stored = StoreGatewayCredential(
            onex_home=onex_home or Path.home() / ".onex"
        ).load_read_credential()
    except Exception:
        return False
    return isinstance(stored, ModelGatewayApiKeyCredential)


def stored_api_key_tenant(onex_home: Path | None = None) -> str | None:
    """The tenant of the API key stored on this machine, or None (also None while a browser sign-in is required).

    A stored key is a valid sign-in (OMN-26044), so ``onex login`` says so instead of asking for another.
    Any trouble reading the stored credential is no key, never a crash.
    """
    if browser_login_required():
        return None
    try:
        stored = StoreGatewayCredential(
            onex_home=onex_home or Path.home() / ".onex"
        ).load_read_credential()
    except Exception:
        return None
    return (
        stored.tenant_slug if isinstance(stored, ModelGatewayApiKeyCredential) else None
    )


def verify_with_gateway(base_url: str, api_key: str) -> str:
    """Ask the gateway which tenant ``api_key`` belongs to; raises ModelOnexError when it will not say."""
    credential = ModelGatewayApiKeyCredential(
        tenant_slug="unverified",
        base_url=base_url,
        api_key=SecretStr(api_key),
        api_key_ref="unverified-api-key",
    )
    verifier = GatewayIdentityVerifier(
        transport=GatewayTransportHttpx(), credential=credential
    )
    return asyncio.run(verifier.verify()).tenant_slug


def sign_in_with_api_key(
    *,
    api_key: str,
    base_url: str,
    onex_home: Path | None = None,
    verify: Verifier | None = None,
) -> str:
    """Store ``api_key`` for ``base_url`` once the gateway names its tenant; returns the tenant slug.

    Refuses while the contract requires a browser sign-in. A key the gateway refuses or cannot answer for
    is never stored: a half sign-in is worse than none.
    """
    if browser_login_required():
        raise ModelOnexError(
            BROWSER_REQUIRED, error_code=EnumCoreErrorCode.AUTHENTICATION_ERROR
        )
    tenant_slug = (verify or verify_with_gateway)(base_url, api_key)
    StoreGatewayCredential(onex_home=onex_home or Path.home() / ".onex").save_api_key(
        tenant_slug=tenant_slug, api_key=api_key, base_url=base_url
    )
    return tenant_slug
