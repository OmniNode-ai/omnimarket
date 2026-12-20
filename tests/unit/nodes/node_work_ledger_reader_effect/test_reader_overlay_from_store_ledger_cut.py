# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader's overlay is a declared setting read from the settings store, the file as fallback (OMN-17427).

Before this, the reader loaded only the file ``ONEX_LEDGER_READER_OVERLAY`` names, so a value set in the
store (page_size_by_query for open-claims and inbox) never reached it. A store that holds the overlay wins; a
store with no record of it leaves the file in force; a store that does not answer refuses.
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_work_ledger_reader_effect import (
    overlay as overlay_module,
)
from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    EnumReaderQuery,
    ModelReaderOverlay,
)
from omnimarket.nodes.node_work_ledger_reader_effect.overlay import (
    NODE_NAME,
    load_overlay,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = (
    ROOT / "src/omnimarket/nodes/node_work_ledger_reader_effect/overlay.example.yaml"
)
SET_CONTRACT = (
    ROOT / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)
FILE_ENV = {"ONEX_LEDGER_READER_OVERLAY": str(EXAMPLE)}


class FakeStore:
    def __init__(self, document: object | None, *, fail: bool = False) -> None:
        self._document = document
        self._fail = fail
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        self.asked.append(overlay_id)
        if self._fail:
            raise ConnectionError("down")
        if self._document is None:
            return None
        return {"overlay_id": overlay_id, "document": self._document}


def _stored_document() -> dict[str, object]:
    document = yaml.safe_load(EXAMPLE.read_text())
    document["page_size_by_query"] = {"open-claims": 400, "inbox": 400}
    return document


def test_a_store_document_wins_over_the_file() -> None:
    store = FakeStore(_stored_document())
    overlay = load_overlay(FILE_ENV, store=store)
    assert store.asked == [NODE_NAME]
    assert overlay.page_size_by_query == {
        EnumReaderQuery.OPEN_CLAIMS: 400,
        EnumReaderQuery.INBOX: 400,
    }


def test_a_store_with_no_record_leaves_the_file_in_force() -> None:
    overlay = load_overlay(FILE_ENV, store=FakeStore(None))
    assert overlay.page_size_by_query == {}


def test_a_store_that_does_not_answer_refuses_and_never_reads_the_file() -> None:
    with pytest.raises(NodeOverlayError, match="did not answer"):
        load_overlay(FILE_ENV, store=FakeStore(None, fail=True))


def test_the_runtime_entry_reads_the_overlay_through_the_declared_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = FakeStore(_stored_document())
    monkeypatch.setattr(
        overlay_module, "resolve_declared_overlay_store", lambda _environ: store
    )
    overlay = overlay_module.load_declared_overlay(FILE_ENV)
    assert overlay.page_size_by_query[EnumReaderQuery.INBOX] == 400


def test_the_overlay_is_declared_settable_as_a_whole_document() -> None:
    rows = yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
    (row,) = [
        r
        for r in rows
        if r["overlay_id"] == NODE_NAME and r.get("whole_document") is True
    ]
    assert row["whole_document"] is True
    assert row["loader_asserted"] is False
    module, _, name = str(row["document_model"]).partition(":")
    assert getattr(importlib.import_module(module), name) is ModelReaderOverlay
