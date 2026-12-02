# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's current document of each declared overlay, for the drift read to validate."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from omnimarket.nodes.node_overlay_drift_effect.models.model_overlay_drift import (
    ModelStoreDocument,
)
from omnimarket.nodes.node_overlay_drift_effect.protocols import StoreDocumentsError

#: Reads one overlay's current document from the store; raises ``KeyError`` when the store holds none and
#: ``StoreDocumentsError`` when the store cannot be read.
DocumentReader = Callable[[str], Mapping[str, object]]


class ReaderStoreDocuments:
    """Each declared (overlay id, model) read through ``reader``; an overlay the store holds none of is named absent."""

    def __init__(self, declared: Mapping[str, str], reader: DocumentReader) -> None:
        self._declared = dict(declared)
        self._reader = reader
        self._absent: tuple[str, ...] = ()

    def documents(self) -> tuple[ModelStoreDocument, ...]:
        found: list[ModelStoreDocument] = []
        absent: list[str] = []
        for overlay_id, model in sorted(self._declared.items()):
            try:
                document = self._reader(overlay_id)
            except KeyError:
                absent.append(overlay_id)
                continue
            found.append(
                ModelStoreDocument(
                    overlay_id=overlay_id,
                    model=model,
                    text=json.dumps(dict(document), sort_keys=True),
                )
            )
        self._absent = tuple(absent)
        return tuple(found)

    def absent(self) -> tuple[str, ...]:
        return self._absent


class InMemoryStoreDocuments(ReaderStoreDocuments):
    """The twin for tests: documents held in a dict, a missing key is an absent overlay, ``None`` an unreadable store."""

    def __init__(
        self,
        declared: Mapping[str, str],
        held: Mapping[str, Mapping[str, object]] | None,
    ) -> None:
        def read(overlay_id: str) -> Mapping[str, object]:
            if held is None:
                raise StoreDocumentsError("store-unreadable")
            return held[overlay_id]

        super().__init__(declared, read)


__all__ = ["DocumentReader", "InMemoryStoreDocuments", "ReaderStoreDocuments"]
