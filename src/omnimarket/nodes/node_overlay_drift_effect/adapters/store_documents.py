# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's current documents, each with the document_model its setting declares."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Protocol

import yaml

from omnimarket.nodes.node_overlay_drift_effect.models.model_overlay_drift import (
    ModelStoreDocument,
)
from omnimarket.nodes.node_overlay_drift_effect.protocols import StoreDocumentsError

#: The contract whose ``settable_settings`` name, per overlay, the model the whole document must satisfy.
SETTABLE_CONTRACT = (
    Path(__file__).resolve().parents[2]
    / "node_overlay_setting_set_effect"
    / "contract.yaml"
)


class ProtocolStoreReader(Protocol):
    """The store's snapshot read: the newest record of one overlay, or ``None`` when the store holds none."""

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None: ...

    async def refresh(self) -> None: ...


def declared_document_models(path: Path = SETTABLE_CONTRACT) -> dict[str, str]:
    """Overlay id to document_model, from the settable settings the contract declares.

    One model per overlay: two declared settings of one overlay name the same whole-document model.
    """
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    models: dict[str, str] = {}
    for row in contract.get("settable_settings", ()):
        model = row.get("document_model")
        # A family row names a prefix, not a record: the store reader has no list of its members.
        if not model or row.get("family"):
            continue
        held = models.setdefault(str(row["overlay_id"]), str(model))
        if held != model:
            raise StoreDocumentsError(
                f"{row['overlay_id']}: two document models declared"
            )
    return models


class StoreDocuments:
    """Each declared overlay's newest stored document, as JSON text for the validator.

    An overlay the store holds no record of is not listed: a first set creates it, and nothing is there to judge.
    """

    def __init__(self, reader: ProtocolStoreReader, models: Mapping[str, str]) -> None:
        self._reader = reader
        self._models = dict(models)

    def documents(self) -> tuple[ModelStoreDocument, ...]:
        try:
            return asyncio.run(self._read())
        except StoreDocumentsError:
            raise
        except Exception as exc:
            raise StoreDocumentsError(type(exc).__name__) from None

    async def _read(self) -> tuple[ModelStoreDocument, ...]:
        await self._reader.refresh()
        found: list[ModelStoreDocument] = []
        for overlay_id, model in sorted(self._models.items()):
            record = await self._reader.read_current(overlay_id)
            if record is None:
                continue
            document = record.get("document")
            if not isinstance(document, Mapping):
                raise StoreDocumentsError(f"{overlay_id}-record-has-no-document")
            found.append(
                ModelStoreDocument(
                    overlay_id=overlay_id,
                    model=model,
                    text=json.dumps(document, sort_keys=True),
                )
            )
        return tuple(found)


__all__ = [
    "SETTABLE_CONTRACT",
    "ProtocolStoreReader",
    "StoreDocuments",
    "declared_document_models",
]
