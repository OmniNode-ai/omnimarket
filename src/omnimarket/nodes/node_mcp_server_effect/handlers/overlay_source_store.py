# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The MCP server's allow list, read from the settings store over the contract default (OMN-26846).

Every listing and every admission reads the overlay ``node_mcp_server_effect`` through
``StoreOverlayReader``, so a value set in the store reaches the next call with no restart. The
contract's ``settings.allowed_tools.default`` applies only when the store answers and holds no
value. A store that cannot be built or read, and a value that is not a list of tool names, refuse
``settings_unreadable``: never an empty list and never the default in their place.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
    packaged_factory,
)
from omnimarket.handlers.overlay_store.reader_store import (
    OverlayAbsentFromStoreError,
    StoreOverlayReader,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    build_overlay_store,
    environ_secrets,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)

PACKAGE = "omnimarket.nodes.node_mcp_server_effect"
OVERLAY_ID = "node_mcp_server_effect"
ALLOWED_TOOLS_KEY = "allowed_tools"


def _default_store() -> ProtocolOverlayStore:
    # The contract names the binding the process environment is read through, as it names the registry reader.
    environment = packaged_factory(PACKAGE, "config", "environment_factory")({})
    bootstrap = environment.environment()
    return build_overlay_store(bootstrap, fetch_secrets=environ_secrets(bootstrap))


def contract_default() -> frozenset[str]:
    return frozenset(
        packaged_contract_value(PACKAGE, "settings", "allowed_tools", "default")
    )


class StoreAllowListSource:
    """Reads the allow list from a store built per read, so no connection outlives its event loop."""

    def __init__(
        self,
        store_factory: Callable[[], ProtocolOverlayStore] = _default_store,
        default: frozenset[str] | None = None,
    ) -> None:
        self._store_factory = store_factory
        self._default = default

    def read(self) -> frozenset[str]:
        try:
            return _run(self._read())
        except McpServerRefusalError:
            raise
        except Exception as exc:
            raise McpServerRefusalError(
                EnumMcpServerRefusal.SETTINGS_UNREADABLE,
                f"the settings store could not be read for overlay {OVERLAY_ID}: "
                f"{type(exc).__name__}: {exc}",
            ) from exc

    async def _read(self) -> frozenset[str]:
        reader = StoreOverlayReader(self._store_factory())
        try:
            record = await reader.read_record(OVERLAY_ID)
        except OverlayAbsentFromStoreError:
            return self._contract_default()
        document = record.get("document")
        if not isinstance(document, dict):
            raise McpServerRefusalError(
                EnumMcpServerRefusal.SETTINGS_UNREADABLE,
                f"the settings store's record of {OVERLAY_ID} holds no document",
            )
        if ALLOWED_TOOLS_KEY not in document:
            return self._contract_default()
        value = document[ALLOWED_TOOLS_KEY]
        if not isinstance(value, list) or not all(
            isinstance(t, str) and t for t in value
        ):
            raise McpServerRefusalError(
                EnumMcpServerRefusal.SETTINGS_UNREADABLE,
                f"overlay {OVERLAY_ID} key {ALLOWED_TOOLS_KEY} must be a list of tool names",
            )
        return frozenset(t for t in value if isinstance(t, str))

    def _contract_default(self) -> frozenset[str]:
        return self._default if self._default is not None else contract_default()


def _run[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` to completion; on a thread of its own when the caller already runs an event loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


__all__ = [
    "ALLOWED_TOOLS_KEY",
    "OVERLAY_ID",
    "StoreAllowListSource",
    "contract_default",
]
