# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a record of operating limits from the settings store, or say which keys were not read (OMN-28340).

The store is the one ``onex settings get`` reads: the store the process declares, else the lane's snapshot of it. No
file, environment value or code default stands in for a record: a record that is absent, unanswered, incomplete or
invalid raises :class:`LimitsUnreadError`. A host unit declares no overlay root, so it asks for ``host_files`` and
reaches its lane's store through the roots ``onex settings get`` searches.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import (
    document_from_store,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_lane_overlay_store,
    resolve_process_overlay_store,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore


class LimitsUnreadError(RuntimeError):
    """A limits record was not read; ``keys`` names every key the run therefore has no value for."""

    def __init__(self, record: str, keys: tuple[str, ...], why: str) -> None:
        self.record = record
        self.keys = keys
        super().__init__(f"LIMITS_UNREAD: record={record} keys={','.join(keys)}: {why}")


def _process_store() -> ProtocolOverlayStore | None:
    store, _inputs = resolve_process_overlay_store()
    return store


def _host_store() -> ProtocolOverlayStore | None:
    lane = resolve_lane_overlay_store(os.environ, files=True)
    return None if lane is None else lane.store


def read_limits[ModelT: BaseModel](
    record: str,
    model: type[ModelT],
    store: ProtocolOverlayStore | None = None,
    *,
    host_files: bool = False,
) -> ModelT:
    """The stored ``record`` as ``model``, read now."""
    every = tuple(model.model_fields)
    try:
        chosen = _process_store() if store is None else store
        if chosen is None and host_files:
            chosen = _host_store()
        if chosen is None:
            raise LimitsUnreadError(record, every, "no settings store is declared")
        document = document_from_store(chosen, record)
    except LimitsUnreadError:
        raise
    except Exception as exc:
        raise LimitsUnreadError(
            record, every, f"the settings store did not answer ({type(exc).__name__})"
        ) from None
    if document is None:
        raise LimitsUnreadError(record, every, "the store holds no record of it")
    try:
        return model.model_validate(document)
    except ValidationError as exc:
        keys = sorted(
            {
                str(error["loc"][0]) if error["loc"] else "<document>"
                for error in exc.errors(include_input=False, include_context=False)
            }
        )
        raise LimitsUnreadError(
            record, tuple(keys), "a value is missing or invalid"
        ) from None


__all__ = ["LimitsUnreadError", "read_limits"]
