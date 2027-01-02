# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the pin of a delegated code edit before its first model turn (OMN-20514).

A ``kind: harness`` backend the routing overlay declares has no endpoint, so its
pin names no host and the receipt is judged by backend id alone (OMN-28947).
Any other unknown backend, or one with no endpoint URL or no host in it, is
refused, so no model turn is sent before the host a turn will use is known.
"""

from __future__ import annotations

import sys
from urllib.parse import urlparse

from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.inference.bridge_config_loader import resolve_bifrost_backend
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegate_pin import (
    ModelDelegatePinRequest,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.models.model_delegated_code_edit import (
    ModelDelegatePin,
)
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    DelegatePinUnresolvedError,
)


class HandlerDelegatePin:
    """The pin for one backend id, from the routing contract and overlay."""

    @staticmethod
    def handle(request: ModelDelegatePinRequest) -> ModelDelegatePin:
        backend_id = request.backend_id
        backend = resolve_bifrost_backend(backend_id)
        endpoint = "" if backend is None else (backend.endpoint_url or "").strip()
        if not endpoint:
            harness = load_delegation_routing_overlay().backend_by_id().get(backend_id)
            if harness is not None:
                return ModelDelegatePin(
                    backend_id=backend_id,
                    host="",
                    endpoint_url="",
                    model_name=(harness.model_name or "").strip(),
                )
        if backend is None:
            raise DelegatePinUnresolvedError(
                f"backend {backend_id!r} is not in the routing contract"
            )
        host = urlparse(endpoint).hostname or ""
        if not host:
            raise DelegatePinUnresolvedError(
                f"backend {backend_id!r} has no endpoint host to pin "
                f"(endpoint_url={endpoint or 'null'})"
            )
        return ModelDelegatePin(
            backend_id=backend_id,
            host=host,
            endpoint_url=endpoint,
            model_name=(backend.model_name or "").strip(),
        )


def resolve_delegate_pin(backend_id: str) -> ModelDelegatePin:
    """:class:`HandlerDelegatePin` for a caller that holds only the id."""
    return HandlerDelegatePin.handle(ModelDelegatePinRequest(backend_id=backend_id))


def announced_delegate_pin(backend_id: str | None) -> ModelDelegatePin | None:
    """The pin for ``backend_id`` (``None`` for no pin), printed to stderr."""
    if backend_id is None:
        return None
    pin = resolve_delegate_pin(backend_id)
    sys.stderr.write(
        f"delegate pin: backend_id={pin.backend_id} host={pin.host} "
        f"endpoint={pin.endpoint_url} model={pin.model_name or '?'}\n"
    )
    sys.stderr.flush()
    return pin
