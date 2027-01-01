# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The way a cloud request takes to a server the customer named (OMN-28737).

The address that was checked is the address that is connected to. With a check first and
a second lookup by the client, a name could point to a public address for the check and
to an inner one for the request. Each request passes here, so a redirect would too, if a
client were ever told to follow one.
"""

from __future__ import annotations

from typing import Any, Final

import httpx

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_backend_by_endpoint,
)
from omnimarket.handlers.routing.customer_key_terminus import (
    EnumDelegationSurface,
    is_customer_attributed,
    routing_surface_for_runtime,
)
from omnimarket.models.model_tenant_machine_model import OWN_MACHINE_ROUTE
from omnimarket.nodes.node_inference_credentials.container.container_public_address import (
    PUBLIC_ADDRESS,
)
from omnimarket.protocols.protocol_public_address import AddressNotPublicError

#: How many addresses of one name are tried, so a long list cannot hold a call.
_MOST_TRIED: Final = 3


class PublicOnlyTransport(httpx.BaseTransport):
    """Connects to a public address only, and to the very one that was checked."""

    def __init__(self) -> None:
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        name = request.url.raw_host.decode("ascii")
        try:
            addresses = PUBLIC_ADDRESS.handle(name)[:_MOST_TRIED]
        except OSError as exc:
            raise httpx.ConnectError(str(exc), request=request) from exc
        *others, last = addresses
        for address in others:
            try:
                return self._send(request, name, address)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
        return self._send(request, name, last)

    def _send(self, request: httpx.Request, name: str, address: str) -> httpx.Response:
        # The Host header and the name the certificate is checked by stay the server's.
        return self._inner.handle_request(
            httpx.Request(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions={**request.extensions, "sni_hostname": name},
            )
        )

    def close(self) -> None:
        self._inner.close()


class HandlerCustomerServerCall:
    """Chooses the guarded way for a customer's own server, and leaves all else alone."""

    def handle(
        self,
        endpoint_url: str,
        *,
        tenant_id: str | None,
        api_key_ref: str | None,
        route: str | None,
    ) -> dict[str, Any]:
        """The client options for one provider call: the guarded way, or none at all.

        Guarded is a call with a customer's key from the cloud to an address our
        catalogue does not declare. Routing refuses a customer's call without a key in
        the cloud, so one that arrives here is a model on the person's own computer.
        The runtime on that computer, the call a machine makes to its own model, and our
        own work on our own servers may go anywhere, as before.
        """
        from omnimarket.config.settings import get_settings

        if (
            route == OWN_MACHINE_ROUTE
            or not api_key_ref
            or not is_customer_attributed(tenant_id)
            or resolve_byok_backend_by_endpoint(endpoint_url.strip()) is not None
            or routing_surface_for_runtime(
                tenant_id=tenant_id, runtime_tenant_id=get_settings().onex_tenant_id
            )
            is not EnumDelegationSurface.CLOUD
        ):
            return {}
        if PUBLIC_ADDRESS.is_non_public_url(endpoint_url.strip()):
            raise AddressNotPublicError
        return {"transport": PublicOnlyTransport()}


__all__ = ["HandlerCustomerServerCall", "PublicOnlyTransport"]
