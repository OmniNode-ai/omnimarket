# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The way a provider call takes to the server its address names (OMN-28737)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProtocolCustomerServerCall(Protocol):
    """Gives the client options for one provider call."""

    def handle(
        self,
        endpoint_url: str,
        *,
        tenant_id: str | None,
        api_key_ref: str | None,
        route: str | None,
    ) -> dict[str, Any]:
        """The guarded way for a customer's own server in the cloud, else no options.

        Raises:
            AddressNotPublicError: the address is not public as it is written.
        """
        ...


__all__ = ["ProtocolCustomerServerCall"]
