# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A repository routing document may leave the local servers to the settings store (OMN-28334).

The document says so with ``local_endpoints_from_store``. The loader publishes the record without that key, with the
operator-set servers put back, and holds it to every check: a store that holds no servers is refused and nothing is
published.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_store_load_effect.handlers import (
    HandlerOverlayStoreLoad,
    OverlayHomeSource,
    OverlayLoadRefusedError,
)
from tests.unit.delegation.test_task_kind_rung_overlay import _overlay_doc
from tests.unit.nodes.node_overlay_store.support import (
    LOADED_TOPIC,
    NOW,
    FakeBus,
    declared_topic,
    overlay_home,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "delegation_routing"
MARKER = "local_endpoints_from_store"
PINS = (
    f"{OVERLAY_ID} 0123456789 omnimarket.models.delegation."
    "model_delegation_routing_overlay:ModelDelegationRoutingOverlay\n"
)


def _repository_doc() -> dict[str, Any]:
    doc = _overlay_doc()
    del doc["local_endpoints"]
    doc[MARKER] = True
    return doc


async def _load(
    tmp_path: Path,
    repository: dict[str, Any],
    live: InMemoryOverlayStore,
    bus: FakeBus,
) -> None:
    # The shared helper builds the home; this case adds the routing document beside its host table.
    clone = overlay_home(tmp_path)
    folder = next(clone.rglob("overlay.yaml")).parent.parent / OVERLAY_ID
    folder.mkdir()
    (folder / "overlay.yaml").write_text(
        yaml.safe_dump(repository, sort_keys=False), encoding="utf-8"
    )
    (clone / ".omnimarket-node-pins").write_text(PINS, encoding="utf-8")
    await HandlerOverlayStoreLoad(
        source=OverlayHomeSource(clone),
        bus=bus,
        topic=LOADED_TOPIC,
        loaded_by="test",
        clock=lambda: NOW,
        live=live,
        drift_topic=declared_topic("overlay-store-drift"),
        refusal_topic=declared_topic("overlay-store-refused"),
    ).handle(OVERLAY_ID)


def test_a_document_that_leaves_its_servers_to_the_store_is_accepted() -> None:
    overlay = ModelDelegationRoutingOverlay.model_validate(_repository_doc())
    assert overlay.local_endpoints is None
    assert overlay.task_kind_rungs is not None


def test_a_marked_document_that_declares_servers_is_still_checked() -> None:
    doc = _overlay_doc()
    doc[MARKER] = True
    doc["task_kind_rungs"]["routes"][0]["local_backend_id"] = "local-ghost"
    with pytest.raises(ValueError, match="local-ghost"):
        ModelDelegationRoutingOverlay.model_validate(doc)


@pytest.mark.asyncio
async def test_the_published_record_holds_the_stores_servers_and_no_marker(
    tmp_path: Path,
) -> None:
    held = _overlay_doc()
    live = InMemoryOverlayStore()
    assert await live.write_version(
        ModelOverlayStoreRecord(
            overlay_id=OVERLAY_ID,
            digest=document_digest(held),
            document=held,
            source_ref=f"{OVERLAY_ID}@abc",
            loaded_by="test",
            loaded_at=NOW,
            operator_paths=("local_endpoints",),
        ).model_dump(mode="json")
    )
    bus = FakeBus()
    await _load(tmp_path, _repository_doc(), live, bus)
    [payload] = [value for topic, _, value in bus.published if topic == LOADED_TOPIC]
    record = json.loads(payload)
    assert MARKER not in record["document"]
    assert record["document"]["local_endpoints"] == held["local_endpoints"]


@pytest.mark.asyncio
async def test_a_store_that_holds_no_servers_is_refused(tmp_path: Path) -> None:
    bus = FakeBus()
    with pytest.raises(OverlayLoadRefusedError, match=OVERLAY_ID):
        await _load(tmp_path, _repository_doc(), InMemoryOverlayStore(), bus)
    assert not [value for topic, _, value in bus.published if topic == LOADED_TOPIC]
