# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The auto-wired floor fill tick reads its fill overlay from the store its declared source names (OMN-26638)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_wiring import KIND_INPUT
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_command import (
    HandlerFloorFillCommand,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models import (
    ModelFloorFillCommandRequest,
    ModelFloorFillConfig,
    ModelFloorFillEntryResult,
)
from omnimarket.nodes.node_floor_fill_scheduled_effect.handlers.handler_floor_fill_scheduled import (
    HandlerFloorFillScheduled,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = (
    REPO / "src/omnimarket/nodes/node_floor_fill_orchestrator/overlay.example.yaml"
)
NODE = "node_floor_fill_scheduled_effect"
FILL = "node_floor_fill_orchestrator"
T0 = datetime(2026, 12, 15, 4, 0, tzinfo=UTC)


class _Done:
    def handle(
        self, request: ModelFloorFillCommandRequest
    ) -> ModelFloorFillEntryResult:
        return ModelFloorFillEntryResult(exit_code=0, stdout="OK started 0 lanes\n")


def _build(config: ModelFloorFillConfig) -> HandlerFloorFillCommand:
    return cast(HandlerFloorFillCommand, _Done())


def _tick() -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=T0,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=T0,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


async def _seeded_store() -> InMemoryOverlayStore:
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    store = InMemoryOverlayStore()
    await store.write_version(
        ModelOverlayStoreRecord(
            overlay_id=FILL,
            digest=document_digest(document),
            document=document,
            source_ref="ref",
            loaded_by="test",
            loaded_at=T0,
        ).model_dump(mode="json")
    )
    return store


async def test_store_injection_declared_source_is_read_by_the_auto_wired_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Built with the environment alone (as the runtime builds it), the tick reads the fill overlay from the declared store.

    The fill overlay is on no file here, so a tick that reads files fails; a tick that reads the store completes and
    its run line names the store as the settings source.
    """
    store = await _seeded_store()
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.declared_source.build_overlay_store",
        lambda *_args, **_kwargs: store,
    )
    (tmp_path / NODE).mkdir()
    (tmp_path / NODE / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "job_id": "floor_fill",
                "run_interval_seconds": 300,
                "grace_seconds": 60,
                "fill_overlay_id": FILL,
                "profile": "inmemory",
            }
        ),
        encoding="utf-8",
    )
    environ: dict[str, Any] = {
        "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path),
        KIND_INPUT: "store_in_memory",
    }
    handler = HandlerFloorFillScheduled(environ=environ, build_handler=_build)
    event = handler.handle(_tick())
    assert event is not None
    assert (event.outcome, event.detail) == (
        "completed",
        "OK started 0 lanes (settings source: store)",
    )
