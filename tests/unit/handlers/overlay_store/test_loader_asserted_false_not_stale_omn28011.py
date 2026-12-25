# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An overlay declared loader_asserted false is never stale for age on the store read (OMN-28011).

Only a set writes such an overlay, so its record is as old as the last set. The set handler already exempts it from the
live-age bound; the read policy takes the same exemption from the same contract declaration.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import (
    EnumOverlayReadState,
    ModelOverlayReadPolicy,
    ModelOverlayStoreRecord,
    document_digest,
)
from omnimarket.nodes.node_overlay_store_read_effect.handlers import (
    HandlerOverlayStoreRead,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    exit_for,
)
from tests.unit.nodes.node_overlay_store.support import NOW, Reporter, Store

pytestmark = pytest.mark.unit

FOURTEEN_DAYS = timedelta(days=14)
BOUND = 21600
EXEMPT = "claude_harness_tiers"  # declared loader_asserted false
ASSERTED = "lab_hosts"  # declared loader_asserted true
FIXTURE = (
    Path(__file__).parent / "fixtures" / "hook_cloud_forward_record_revision_12.json"
)


def _record(
    overlay_id: str, document: dict[str, Any] | None = None, **extra: Any
) -> ModelOverlayStoreRecord:
    doc = document or {"schema_version": 1}
    fields: dict[str, Any] = {
        "overlay_id": overlay_id,
        "digest": document_digest(doc),
        "document": doc,
        "source_ref": f"{overlay_id}@abc",
        "loaded_by": "test",
        "loaded_at": NOW - FOURTEEN_DAYS,
    }
    fields.update(extra)
    return ModelOverlayStoreRecord(**fields)


def _handler(
    tmp_path: Path, store: Any, overlay_id: str, now: datetime = NOW
) -> HandlerOverlayStoreRead:
    return HandlerOverlayStoreRead(
        store=store,
        snapshot=FileOverlaySnapshot(tmp_path / "snapshot"),
        reporter=Reporter(),
        host="h1",
        policies={
            overlay_id: ModelOverlayReadPolicy(stale_after_s=BOUND, on_stale="read")
        },
        clock=lambda: now,
    )


def test_loader_asserted_false_not_stale(tmp_path: Path) -> None:
    handler = _handler(tmp_path, Store(_record(EXEMPT).model_dump(mode="json")), EXEMPT)
    reading = asyncio.run(handler.handle(EXEMPT))
    assert reading.state is EnumOverlayReadState.FRESH
    assert reading.detail == ""
    assert exit_for((reading,)) == 0


def test_loader_asserted_false_not_stale_when_held_in_the_snapshot(
    tmp_path: Path,
) -> None:
    handler = _handler(tmp_path, Store(down=True), EXEMPT)
    handler._snapshot.write(_record(EXEMPT), written_at=NOW)
    reading = handler.read(EXEMPT)
    assert reading.state is EnumOverlayReadState.FRESH
    assert exit_for((reading,)) == 0


def test_loader_asserted_overlay_of_the_same_age_still_stale(tmp_path: Path) -> None:
    handler = _handler(
        tmp_path, Store(_record(ASSERTED).model_dump(mode="json")), ASSERTED
    )
    reading = asyncio.run(handler.handle(ASSERTED))
    assert reading.state is EnumOverlayReadState.STALE
    assert "over the 21600s bound" in reading.detail


def test_exempt_overlay_the_store_did_not_answer_still_reads_unreadable(
    tmp_path: Path,
) -> None:
    handler = _handler(tmp_path, Store(down=True), EXEMPT)
    reading = asyncio.run(handler.handle(EXEMPT))
    assert reading.state is EnumOverlayReadState.UNREADABLE
    assert exit_for((reading,)) != 0


def test_keep_list_follows_contract() -> None:
    from omnimarket.handlers.overlay_store.age_exempt import (
        loader_unasserted_ids,
        with_declared_age_exemption,
    )

    contract = yaml.safe_load(
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    declared_false = {
        row["overlay_id"]
        for row in contract["settable_settings"]
        if row.get("loader_asserted") is False
    }
    assert declared_false  # positive control
    assert loader_unasserted_ids() == frozenset(declared_false)
    assert ASSERTED not in loader_unasserted_ids()
    # A new overlay declared loader_asserted false is exempt with no second edit.
    extended = {
        "settable_settings": [
            *contract["settable_settings"],
            {"overlay_id": "brand_new_overlay", "loader_asserted": False},
        ]
    }
    assert "brand_new_overlay" in loader_unasserted_ids(extended)
    policies = with_declared_age_exemption(
        {
            "brand_new_overlay": ModelOverlayReadPolicy(
                stale_after_s=BOUND, on_stale="read"
            ),
            ASSERTED: ModelOverlayReadPolicy(stale_after_s=BOUND, on_stale="read"),
        },
        loader_unasserted_ids(extended),
    )
    assert policies["brand_new_overlay"].age_exempt is True
    assert policies[ASSERTED].age_exempt is False


def test_recorded_hook_cloud_forward_record(tmp_path: Path) -> None:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    raw["digest"] = document_digest(raw["document"])
    record = ModelOverlayStoreRecord.model_validate(raw)
    assert record.revision == 12
    sweep = datetime(2026, 12, 21, 20, 0, tzinfo=UTC)
    handler = _handler(tmp_path, Store(down=True), "hook_cloud_forward", sweep)
    handler._snapshot.write(record, written_at=record.loaded_at)
    reading = handler.read("hook_cloud_forward")
    assert reading.age_s is not None
    assert reading.age_s > BOUND
    assert reading.state is EnumOverlayReadState.FRESH
    assert exit_for((reading,)) == 0
