# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store a process's declared source names, for a handler the runtime builds by its constructor alone.

The runtime auto-wires a node's handler from its ``contract.yaml`` and passes it only the bus, so a handler cannot
receive the store as an argument there. The source is declared in two places, read in this order: the process's
bootstrap inputs (``ONEX_SETTINGS_STORE_KIND`` and the inputs of its kind), then the bootstrap file the process names in
``ONEX_BOOTSTRAP_FILE`` or, when it names none, the one the store provision node's overlay declares (``bootstrap_file``).
A process that declares neither has no store, and the caller keeps the overlay file in force (bootstrap mode). A declared
source that cannot be read or built raises: it is never skipped.

The store's secrets come from the process environment first and, when the bootstrap declares ``ONEX_INFISICAL_KIND=infisical``,
from Infisical with the host identity the process carries (OMN-26906), so a host declares its store once, in its bootstrap
file and its identity, and no process environment has to hold the password.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from omnimarket.adapters.host_identity_secrets import host_identity_fetcher
from omnimarket.handlers.node_overlay_reader import find_node_overlay
from omnimarket.handlers.overlay_store.bootstrap_file import parse_bootstrap_file
from omnimarket.handlers.overlay_store.store_backend_registry import (
    ProtocolStoreBackend,
)
from omnimarket.handlers.overlay_store.store_wiring import (
    KIND_INPUT,
    build_overlay_store,
)

if TYPE_CHECKING:
    # Annotation only: importing the SPI protocol package costs a read process about a second (OMN-27756).
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

PROVISION_NODE = "node_settings_store_provision_effect"
PROVISION_BOOTSTRAP_KEY = "bootstrap_file"
BOOTSTRAP_FILE_ENV = "ONEX_BOOTSTRAP_FILE"


def _declared_bootstrap_inputs(environ: Mapping[str, str]) -> dict[str, str]:
    """The bindings of the bootstrap file the process names, else the provision overlay declares; none when neither does."""
    declared = environ.get(BOOTSTRAP_FILE_ENV, "").strip()
    if not declared:
        overlay = find_node_overlay(PROVISION_NODE, environ)
        if overlay is None:
            return {}
        document = yaml.safe_load(overlay.read_text(encoding="utf-8"))
        named = (
            document.get(PROVISION_BOOTSTRAP_KEY)
            if isinstance(document, dict)
            else None
        )
        if not isinstance(named, str) or not named.strip():
            return {}
        declared = named
    return parse_bootstrap_file(Path(declared).expanduser().read_text(encoding="utf-8"))


def resolve_declared_overlay_store(
    environ: Mapping[str, str],
    *,
    backends: Mapping[str, ProtocolStoreBackend] | None = None,
    bootstrap_overlay: bool = True,
) -> ProtocolOverlayStore | None:
    """The store the declared source names, or None when the process declares none.

    ``bootstrap_overlay=False`` (the customer-path read, OMN-27465) names the store from the process's own inputs alone and
    never opens an overlay root to find the bootstrap file.
    """
    inputs = dict(environ)
    if bootstrap_overlay and not inputs.get(KIND_INPUT, "").strip():
        inputs = {**_declared_bootstrap_inputs(environ), **environ}
    if not inputs.get(KIND_INPUT, "").strip():
        return None
    return build_overlay_store(
        inputs,
        backends=backends,
        fetch_secrets=host_identity_fetcher(inputs),
    )


__all__ = ["resolve_declared_overlay_store"]
