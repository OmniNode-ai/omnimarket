# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerFileRecordStore: the durable keyed record row, one JSON document in the serve tick's state directory.

The serve tick is a new process each pass, so a pending row must outlive the pass that wrote it: a crash between the
gateway write and its completion is retried from here. Every operation takes an exclusive file lock and replaces the
document atomically, so two overlapping passes keep one row per (repository, slot date).
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_attribution_record import (
    ModelPublishedAttributionRecord,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_collect_serve import (
    ModelRecordKept,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_miss_collect import (
    ModelCollectServeOverlay,
)

DOCUMENT = "records.json"
LOCK = "records.lock"
PENDING = "pending"
PUBLISHED = "published"


class HandlerFileRecordStore:
    """``ProtocolRecordStore`` over one locked JSON document."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._serve = container.get_service(ModelCollectServeOverlay)

    def handle(self, request: ModelPublishedAttributionRecord) -> ModelRecordKept:
        """Keep the night's row."""
        return ModelRecordKept(created=self.upsert_pending(request))

    @contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        directory = Path(self._serve.state_dir)
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / LOCK).open("a+") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                path = directory / DOCUMENT
                document: dict[str, Any] = (
                    json.loads(path.read_text(encoding="utf-8"))
                    if path.exists()
                    else {}
                )
                before = json.dumps(document, sort_keys=True)
                yield document
                if json.dumps(document, sort_keys=True) != before:
                    held = directory / (DOCUMENT + ".tmp")
                    held.write_text(
                        json.dumps(document, sort_keys=True), encoding="utf-8"
                    )
                    os.replace(held, path)
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def upsert_pending(self, record: ModelPublishedAttributionRecord) -> bool:
        with self._locked() as rows:
            if record.key in rows:
                return False
            rows[record.key] = {
                "record": record.model_dump(mode="json"),
                "status": PENDING,
            }
            return True

    def unpublished(self) -> tuple[ModelPublishedAttributionRecord, ...]:
        with self._locked() as rows:
            return tuple(
                ModelPublishedAttributionRecord.model_validate(row["record"])
                for row in rows.values()
                if row["status"] == PENDING
            )

    def mark_published(self, key: str) -> None:
        with self._locked() as rows:
            rows[key]["status"] = PUBLISHED

    def is_published(self, repository: str, slot_date: date) -> bool:
        with self._locked() as rows:
            row = rows.get(f"{repository}|{slot_date.isoformat()}")
            return row is not None and row["status"] == PUBLISHED

    def get(
        self, repository: str, slot_date: date
    ) -> ModelPublishedAttributionRecord | None:
        with self._locked() as rows:
            row = rows.get(f"{repository}|{slot_date.isoformat()}")
            return (
                ModelPublishedAttributionRecord.model_validate(row["record"])
                if row
                else None
            )


__all__: list[str] = ["HandlerFileRecordStore"]
