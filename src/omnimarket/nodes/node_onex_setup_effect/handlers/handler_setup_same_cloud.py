# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A provider key goes only to the cloud and team a person said yes to (OMN-27629)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import click
from omnibase_core.cli.cli_user_config import user_config_path
from omnibase_core.errors.model_onex_error import ModelOnexError
from omnibase_infra.gateway.client.store_gateway_credential import (
    StoreGatewayCredential,
)
from omnibase_infra.gateway.models.model_gateway_api_key import (
    ModelGatewayApiKeyCredential,
)
from pydantic import SecretStr

__all__ = ["HandlerSetupSameCloud"]


class HandlerSetupSameCloud:
    """For ``onex secret register-tenant-key``, which reads where to send only when it
    runs: by then another window may have set up another cloud or team."""

    def handle(
        self,
        refuse: Callable[[str], None],
        provider: str,
        read: Callable[[], tuple[str, SecretStr, Any] | None],
        host: str | None,
        store_choice: str,
        expected: tuple[str, str] | None,
        tenant: str | None = None,
    ) -> tuple[str, SecretStr, Any] | None:
        """The signed-in gateway that gets the key, as ``read`` finds it; None for the
        bus, which ``--host`` and ``--store central`` keep to and which needs a tenant.
        ``refuse`` ends the command for a ``provider`` that onex does not offer: first,
        so that the person hears that reason and not one about the sign-in.

        With ``expected``, a gateway address and a team, any other one is refused. So is
        a ``tenant`` that is not the signed-in one: the gateway is not told the name and
        would store the key for the signed-in team. The team is read together with the
        cloud key that is about to be used, so a change between the two reads is refused
        too."""
        refuse(f"llm.{provider}.api_key")
        signed_in = read() if host is None and store_choice == "local" else None
        if expected is None and signed_in is None and tenant is None:
            raise click.ClickException(
                "--tenant is required unless this machine is signed in to a gateway "
                "(run 'onex cloud login'); nothing was stored."
            )
        if expected is None and (tenant is None or signed_in is None):
            return signed_in
        try:
            stored = StoreGatewayCredential(
                onex_home=user_config_path().parent
            ).load_read_credential()
        except ModelOnexError:
            stored = None
        if (
            signed_in is None
            or not isinstance(stored, ModelGatewayApiKeyCredential)
            or (stored.base_url, stored.api_key) != signed_in[:2]
            or expected not in (None, (stored.base_url, stored.tenant_slug))
        ):
            raise click.ClickException(
                "the cloud set up on this computer has changed; nothing was sent."
            )
        if tenant not in (None, stored.tenant_slug):
            raise click.ClickException(
                f"--tenant names another tenant, {tenant!r}: this computer is signed in "
                f"for {stored.tenant_slug!r}. Nothing was sent."
            )
        return signed_in
