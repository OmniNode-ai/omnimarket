# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer-path settings read (OMN-27465): an explicit document, then the settings store, then the caller's default.

A customer's install has no overlay clone and no overlay root, so a node on the customer path reads its settings here:
the document it is handed, else the record of the injected store (the process's declared store when none is injected),
else its own contract default. No overlay file, root or clone is opened. A store that does not answer refuses; a store
that holds no record of the setting yields the default, or ``NodeOverlayNotFoundError`` when the caller has none. With
no store named, nothing was asked, and the refusal says that and not that a record is missing.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
    NodeOverlayStoreUnansweredError,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore


def read_store_record(
    store: ProtocolOverlayStore, overlay_id: str
) -> Mapping[str, object] | None:
    """The store's current record of ``overlay_id`` from sync code, in or out of a running event loop."""
    coroutine = store.read_current(overlay_id)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coroutine)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coroutine).result()


def document_from_store(store: ProtocolOverlayStore, overlay_id: str) -> object | None:
    """The injected store's document for ``overlay_id``, or ``None`` when the store holds no record of it.

    A store that does not answer, or holds a record with no document, refuses: it never reads as absent.
    """
    try:
        record = read_store_record(store, overlay_id)
    except (
        Exception
    ) as exc:  # any backend failure is one fact: the store did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{overlay_id}: the settings store did not answer ({type(exc).__name__})",
            overlay_id=overlay_id,
        ) from None
    if record is None:
        return None
    document = record.get("document")
    if not isinstance(document, dict):
        raise NodeOverlayError(
            f"{overlay_id}: the settings store's record holds no document"
        )
    return document


def declared_store_from_inputs(
    overlay_id: str,
    environ: Mapping[str, str] | None = None,
    *,
    bootstrap_overlay: bool = False,
) -> ProtocolOverlayStore | None:
    """The store the process's own inputs declare, or ``None`` when they declare none.

    No bootstrap file is read unless ``bootstrap_overlay`` asks for it, as a lab node does.
    """
    from omnimarket.handlers.overlay_store.declared_source import (
        resolve_declared_overlay_store,
    )

    try:
        return resolve_declared_overlay_store(
            os.environ if environ is None else environ,
            bootstrap_overlay=bootstrap_overlay,
        )
    except (
        Exception
    ) as exc:  # any wiring failure is one fact: the declared store did not answer
        raise NodeOverlayStoreUnansweredError(
            f"{overlay_id}: the declared settings store did not answer; it could not be built "
            f"({type(exc).__name__})",
            overlay_id=overlay_id,
        ) from None


def load_store_setting[ModelT: BaseModel](
    overlay_id: str,
    model: type[ModelT],
    environ: Mapping[str, str] | None = None,
    *,
    explicit: object | None = None,
    store: ProtocolOverlayStore | None = None,
    default: ModelT | None = None,
    missing_message: str | None = None,
) -> ModelT:
    """Validate an explicit document, else the store's document, else ``default``; open no file, root or clone."""
    source = f"explicit setting {overlay_id}"
    raw: object | None = explicit
    if raw is None:
        chosen = (
            store
            if store is not None
            else declared_store_from_inputs(overlay_id, environ)
        )
        if chosen is None:
            missing_message = (
                f"{overlay_id}: no settings store is named, so none was read"
            )
        else:
            raw = document_from_store(chosen, overlay_id)
        source = f"settings store overlay {overlay_id}"
    if raw is None:
        if default is not None:
            return default
        raise NodeOverlayNotFoundError(
            missing_message
            or f"{overlay_id}: the settings store holds no record of it and the node has no contract default",
            overlay_id=overlay_id,
        )
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        fields = sorted(
            {
                ".".join(str(part) for part in err["loc"]) or "<document>"
                for err in exc.errors(include_input=False, include_context=False)
            }
        )
        raise NodeOverlayError(
            f"{source} is invalid for {overlay_id} (ValidationError): fields {fields}"
        ) from None


__all__ = [
    "declared_store_from_inputs",
    "document_from_store",
    "load_store_setting",
    "read_store_record",
]
