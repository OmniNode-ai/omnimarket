# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a record of operating limits from the settings store, or say which keys were not read (OMN-28340).

The store is the one ``onex settings get`` reads: the store the process declares, else the lane's snapshot of it. A
process that names neither reads the record its install ships; a record missing from a named store is never filled
from it. No environment value or code default stands in for a record: a record that is absent, unanswered,
incomplete or invalid raises :class:`LimitsUnreadError`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import (
    document_from_store,
)
from omnimarket.handlers.overlay_store.declared_source import (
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


def _process_store(*, own_reader: bool = False) -> ProtocolOverlayStore | None:
    store, _inputs = resolve_process_overlay_store(own_reader=own_reader)
    return store


def read_limits[ModelT: BaseModel](
    record: str,
    model: type[ModelT],
    store: ProtocolOverlayStore | None = None,
    *,
    own_reader: bool = False,
) -> ModelT:
    """The stored ``record`` as ``model``; ``own_reader`` reads it now and not from the process's earlier read."""
    # Imported here: the node's package imports the command limits, which import this module.
    from omnimarket.nodes.node_overlay_store_read_effect import (
        HandlerLimitsRecord,
        InstallRecordError,
    )

    every = tuple(model.model_fields)
    try:
        chosen: ProtocolOverlayStore | None
        if store is not None:
            chosen = store
        else:
            chosen = _process_store(own_reader=True) if own_reader else _process_store()
        document = (
            HandlerLimitsRecord.shipped(record)
            if chosen is None
            else document_from_store(chosen, record)
        )
    except InstallRecordError as exc:
        raise LimitsUnreadError(
            record, every, f"no settings store is declared{exc}"
        ) from None
    except Exception as exc:
        raise LimitsUnreadError(
            record, every, f"the settings store did not answer ({type(exc).__name__})"
        ) from None
    if document is None:
        raise LimitsUnreadError(record, every, "the store holds no record of it")
    try:
        limits = model.model_validate(document)
    except ValidationError as exc:
        raise LimitsUnreadError(
            record,
            HandlerLimitsRecord.refused_keys(exc),
            "a value is missing or invalid",
        ) from None
    HandlerLimitsRecord.count(record, every)
    return limits


__all__ = ["LimitsUnreadError", "read_limits"]
