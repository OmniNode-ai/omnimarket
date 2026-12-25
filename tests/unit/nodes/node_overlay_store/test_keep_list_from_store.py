# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader's keep-list is a store setting beside the overlay file's bootstrap pointer (OMN-20804).

RULING 2026-12-10T12:18:31Z: overlay files carry bootstrap pointers and default contract parameters only, and an operational setting
is a store write. Which overlay documents a host keeps a snapshot of is operational, yet the reader took it from its own overlay file alone, a
file the overlay home's bootstrap-only check refuses to change, so a new kept overlay could never land. The
keep-list the store holds under ``overlay_store_keep_list`` joins the file's: a refresh reads it first, keeps what it names, and a
consumer's read (no broker) takes the same list from the snapshot that refresh wrote.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.keep_list import (
    KEEP_LIST_OVERLAY_ID,
    kept_policies,
)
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
from tests.unit.nodes.node_overlay_store.support import (
    BOUND,
    NOW,
    Reporter,
    record,
)

pytestmark = pytest.mark.unit

UMBRELLA = {"umbrella_tickets": ["OMN-1"]}
KEEP = {
    "kept": {
        "node_umbrella_ticket_compute": {"stale_after_s": 21600, "on_stale": "read"}
    }
}


def _record(overlay_id: str, document: Mapping[str, Any]) -> ModelOverlayStoreRecord:
    body = dict(document)
    return ModelOverlayStoreRecord(
        overlay_id=overlay_id,
        digest=document_digest(body),
        document=body,
        source_ref=f"{overlay_id}@store-first-record",
        loaded_by="test",
        loaded_at=NOW,
    )


class Store:
    """Answers with the record of the id it was asked for, or nothing."""

    def __init__(self, records: Mapping[str, ModelOverlayStoreRecord]) -> None:
        self._records = records
        self.asked: list[str] = []

    async def write_version(self, record_: Mapping[str, Any]) -> bool:
        return True

    async def read_current(self, overlay_id: str) -> Mapping[str, Any] | None:
        self.asked.append(overlay_id)
        held = self._records.get(overlay_id)
        return None if held is None else held.model_dump(mode="json")


FILE_POLICIES = {
    "lab_hosts": ModelOverlayReadPolicy(stale_after_s=BOUND, on_stale="read")
}


def _handler(
    tmp_path: Path, records: Mapping[str, ModelOverlayStoreRecord]
) -> tuple[HandlerOverlayStoreRead, Reporter]:
    reporter = Reporter()
    snapshot = FileOverlaySnapshot(tmp_path / "snapshot")
    return (
        HandlerOverlayStoreRead(
            store=Store(records),
            snapshot=snapshot,
            reporter=reporter,
            host="h1",
            policies=kept_policies(FILE_POLICIES, snapshot),
            clock=lambda: NOW + timedelta(seconds=1),
        ),
        reporter,
    )


async def test_a_refresh_keeps_an_overlay_the_store_keep_list_names(
    tmp_path: Path,
) -> None:
    handler, _ = _handler(
        tmp_path,
        {
            "lab_hosts": record(),
            KEEP_LIST_OVERLAY_ID: _record(KEEP_LIST_OVERLAY_ID, KEEP),
            "node_umbrella_ticket_compute": _record(
                "node_umbrella_ticket_compute", UMBRELLA
            ),
        },
    )
    readings = await handler.refresh_all()
    kept = {r.overlay_id: r.state for r in readings}
    assert kept["node_umbrella_ticket_compute"] is EnumOverlayReadState.FRESH
    assert kept["lab_hosts"] is EnumOverlayReadState.FRESH
    snapshot = FileOverlaySnapshot(tmp_path / "snapshot")
    assert snapshot.read_document("node_umbrella_ticket_compute") == UMBRELLA


async def test_a_refresh_with_no_keep_list_in_the_store_keeps_the_files_list_and_does_not_fail(
    tmp_path: Path,
) -> None:
    handler, _ = _handler(tmp_path, {"lab_hosts": record()})
    readings = await handler.refresh_all()
    assert [r.overlay_id for r in readings] == ["lab_hosts"]
    assert all(r.state is not EnumOverlayReadState.UNREADABLE for r in readings)


async def test_a_consumer_read_takes_the_keep_list_from_the_snapshot_a_refresh_wrote(
    tmp_path: Path,
) -> None:
    handler, _ = _handler(
        tmp_path,
        {
            "lab_hosts": record(),
            KEEP_LIST_OVERLAY_ID: _record(KEEP_LIST_OVERLAY_ID, KEEP),
            "node_umbrella_ticket_compute": _record(
                "node_umbrella_ticket_compute", UMBRELLA
            ),
        },
    )
    await handler.refresh_all()
    policies = kept_policies(FILE_POLICIES, FileOverlaySnapshot(tmp_path / "snapshot"))
    assert set(policies) == {
        "lab_hosts",
        "node_umbrella_ticket_compute",
        KEEP_LIST_OVERLAY_ID,
    }


def test_the_file_list_alone_answers_when_no_snapshot_of_the_keep_list_exists(
    tmp_path: Path,
) -> None:
    policies = kept_policies(FILE_POLICIES, FileOverlaySnapshot(tmp_path / "snapshot"))
    assert set(policies) == {"lab_hosts", KEEP_LIST_OVERLAY_ID}


async def test_an_invalid_keep_list_in_the_store_leaves_the_files_list_and_says_so(
    tmp_path: Path,
) -> None:
    handler, _ = _handler(
        tmp_path,
        {
            "lab_hosts": record(),
            KEEP_LIST_OVERLAY_ID: _record(
                KEEP_LIST_OVERLAY_ID, {"kept": {"x": {"on_stale": "never"}}}
            ),
        },
    )
    readings = await handler.refresh_all()
    by_id = {r.overlay_id: r for r in readings}
    assert by_id["lab_hosts"].state is EnumOverlayReadState.FRESH
    assert by_id[KEEP_LIST_OVERLAY_ID].state is EnumOverlayReadState.UNREADABLE
    assert "x" not in kept_policies(
        FILE_POLICIES, FileOverlaySnapshot(tmp_path / "snapshot")
    )


def test_a_consumer_handler_built_from_the_files_list_alone_answers_a_store_kept_overlay(
    tmp_path: Path,
) -> None:
    """The consumer's read builds its handler from the file's list and touches no broker: the snapshot a refresh wrote names the rest."""
    snapshot = FileOverlaySnapshot(tmp_path / "snapshot")
    for stored in (
        _record(KEEP_LIST_OVERLAY_ID, KEEP),
        _record("node_umbrella_ticket_compute", UMBRELLA),
    ):
        snapshot.write(stored, written_at=NOW)
    consumer = HandlerOverlayStoreRead(
        store=Store({}),
        snapshot=snapshot,
        reporter=Reporter(),
        host="h1",
        policies=FILE_POLICIES,
        clock=lambda: NOW + timedelta(seconds=1),
    )
    assert consumer.read_document("node_umbrella_ticket_compute").document == UMBRELLA
