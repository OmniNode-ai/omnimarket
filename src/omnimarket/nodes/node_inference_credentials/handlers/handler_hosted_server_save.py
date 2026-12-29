# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused save of a provider key, and the refusal of a customer's own server."""

from __future__ import annotations

import asyncio
from typing import NoReturn

from omnimarket.nodes.node_inference_credentials.container.container_public_address import (
    PUBLIC_ADDRESS,
)
from omnimarket.protocols.protocol_public_address import (
    ADDRESS_NOT_PUBLIC_MESSAGE,
    ADDRESS_NOT_PUBLIC_OUTCOME,
)


class CredentialKeyRefusedError(ValueError):
    """The provider refused this key, or offers it none of the catalogue's models.

    OMN-20157. Raised by ``register_inference_credential`` BEFORE anything is
    stored or published, when the provider's own list-models endpoint, asked
    with the key, refuses it (``rejected``), refuses on the account's billing
    (``billing``) or lists no model the catalogue prefers for that provider
    (``no_match``). Carries the typed outcome and the customer-facing message,
    which quotes the provider with credential shapes scrubbed; never the key. A
    ``ValueError`` so the intake route treats it as the customer's input.
    """

    def __init__(self, provider: str, outcome: str, message: str) -> None:
        self.provider = provider
        self.outcome = outcome
        super().__init__(message)


class HandlerHostedServerSave:
    """Refuses a hosted save that names a server; the text says which of two reasons."""

    async def handle(self, provider: str, base_url: str) -> NoReturn:
        """An address that is not public is refused first (OMN-28737).

        So that holds whether public ones may be saved or not. Today they may not.
        """
        if not await asyncio.to_thread(PUBLIC_ADDRESS.points_to_public, base_url):
            raise CredentialKeyRefusedError(
                provider, ADDRESS_NOT_PUBLIC_OUTCOME, ADDRESS_NOT_PUBLIC_MESSAGE
            )
        raise ValueError(
            "Custom URLs require explicit local endpoint registration; hosted intake cannot request private-network discovery"
        )


__all__ = ["CredentialKeyRefusedError", "HandlerHostedServerSave"]
