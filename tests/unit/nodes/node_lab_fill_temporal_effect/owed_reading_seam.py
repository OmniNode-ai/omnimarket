# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One fill pass over an in-memory queue, a settings store stand-in and a list of owed readings."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.readings_owed import ModelReadingOwed, ModelReadingsOwedList
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def settings_store(document: dict[str, object] | None) -> InMemoryOverlayStore:
    """The settings store holding the owed-readings record, or none of it."""
    store = InMemoryOverlayStore()
    if document is not None:
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": "lane_queue_owed_readings",
                    "loaded_at": NOW.isoformat(),
                    "document": document,
                }
            )
        )
    return store


class SilentStore(InMemoryOverlayStore):
    """A settings store that does not answer."""

    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None:
        raise OSError("the settings store did not answer")


def owed(ticket: str, label: str, **changed: Any) -> ModelReadingOwed:
    values: dict[str, Any] = {
        "ticket_id": ticket,
        "label": label,
        "criterion_hash": "a" * 64,
        "repositories": ("omnimarket",),
        "criterion_text": f"{label}: integrated: the thing of {ticket} runs",
        "merged_changes": ("omnimarket@0123456789ab",),
    }
    return ModelReadingOwed.model_validate({**values, **changed})


def listing(
    *entries: ModelReadingOwed,
    run_id: str = "run-1",
    finished_at: datetime = NOW - timedelta(seconds=10),
) -> tuple[bytes, ...]:
    return (
        ModelReadingsOwedList(
            run_id=run_id,
            finished_at=finished_at,
            trigger="schedule",
            readings_owed=entries,
        )
        .model_dump_json()
        .encode("utf-8"),
    )


class Pass:
    def __init__(
        self,
        root: Any,
        publications: Sequence[bytes],
        max_lines: int = 10,
        limits: InMemoryOverlayStore | None = None,
    ) -> None:
        self.root = Path(str(root))
        self.publications = publications
        self.store = InMemoryFloorStateStore()
        self.limits = limits or settings_store(
            {"max_lines_per_pass": max_lines, "max_list_age_seconds": 3600}
        )
        self.reads = 0

    def queue(self) -> HandlerFloorFillWorkQueue:
        return HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: NOW, lease_ttl_seconds=600
        )

    def read_list(self) -> Sequence[bytes]:
        self.reads += 1
        return self.publications

    def read(self) -> dict[str, Any]:
        return fill.queue_owed_readings(
            fill.load_queue_config(str(self.root)),
            self.queue(),
            {},
            lambda: NOW,
            read_list=self.read_list,
            limits_store=self.limits,
        )

    def brief(self, lane: str) -> str:
        cells = (self.queue().document(lane) or "").split("\t")
        return cells[5].replace("\\n", "\n")
