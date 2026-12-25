# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool's token reader over the machine's declared secret store (OMN-21148).

RULING 2026-12-10T02:37:10Z: no lab host keeps a key in a file, an env file or its local credential
table. On a machine whose overlay names a secret store, a pool label's token is read by reference,
``secret://onex/claude_oauth/<label>`` (the contract's ``claude_oauth`` namespace), and nothing on the
machine is consulted when the store has no value. A machine with no store block (a customer laptop)
declares nothing here and the pool keeps its own table. An overlay that cannot be read counts as
declared, so a broken block refuses rather than falling back to a local copy.
"""

from __future__ import annotations

from pathlib import Path

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretStoreRefusedError,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)
from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
)
from omnimarket.nodes.node_secret_store_effect.adapters import LOCAL_PROVIDER
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)

_NAMESPACE = "claude_oauth"


class PoolTokenStoreReader:
    """Reads one pool label's token through the secret store node's handler."""

    def __init__(
        self,
        handler: HandlerSecretStore | None = None,
        *,
        onex_home: Path | None = None,
    ) -> None:
        self._handler = handler or HandlerSecretStore(
            onex_home=onex_home,
            unconfigured_overlay=ModelSecretStoreOverlay(provider=LOCAL_PROVIDER),
        )

    def declared(self) -> bool:
        """Whether this machine's overlay names a store other than its own database."""
        return self._handler.configured_provider() != LOCAL_PROVIDER

    def reference(self, label: str) -> str:
        """The store reference of ``label``'s token; a reference, never a value."""
        prefix = service_endpoint_url("internal_targets.secret_reference_prefix")
        return f"{prefix}{_NAMESPACE}/{label}"

    async def labels(self) -> tuple[str, ...]:
        """Every label the store holds a pool token under, by name (OMN-27099); never a value."""
        result = await self._handler.handle(
            ModelSecretStoreRequest(
                operation=EnumSecretStoreOperation.LIST,
                folder=self._handler.namespace_folder(_NAMESPACE),
            ),
            report_detail=False,
        )
        if result.outcome is not EnumSecretStoreOutcome.LISTED:
            detail = f" ({result.detail})" if result.detail else ""
            raise SecretStoreRefusedError(
                f"the pool's logins could not be listed from this machine's secret store: "
                f"it answered {result.outcome.value}{detail}. No fallback is permitted.",
                outcome=result.outcome.value,
            )
        return tuple(result.keys or ())

    async def get(self, label: str) -> str | None:
        """The token the store holds for ``label``, or ``None`` when it holds none."""
        result = await self._handler.handle(
            ModelSecretStoreRequest(
                operation=EnumSecretStoreOperation.RESOLVE,
                reference=self.reference(label),
            ),
            report_detail=False,
        )
        if result.outcome is EnumSecretStoreOutcome.NOT_FOUND:
            return None
        if (
            result.outcome is not EnumSecretStoreOutcome.RESOLVED
            or result.value is None
        ):
            detail = f" ({result.detail})" if result.detail else ""
            raise SecretStoreRefusedError(
                f"{self.reference(label)} could not be read from this machine's secret "
                f"store: it answered {result.outcome.value}{detail}. No fallback is permitted.",
                outcome=result.outcome.value,
            )
        return result.value.get_secret_value()
