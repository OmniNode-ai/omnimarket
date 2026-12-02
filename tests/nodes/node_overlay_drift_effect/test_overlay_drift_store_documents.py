# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The drift read judges each overlay's current store document through its document_model.

The case that was live: the store row of delegation_check_responders named a tier the model refuses
(``claude_api``), the probe's loader refused it, and the pinned overlay files were all accepted, so the
daily reading said WORKING. A known good document passes; the known bad one fails and is named by
field, never by value.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.nodes.node_overlay_drift_effect.adapters.store_documents import (
    SETTABLE_CONTRACT,
    StoreDocuments,
    declared_document_models,
)
from omnimarket.nodes.node_overlay_drift_effect.models.model_overlay_drift import (
    ModelOverlayDriftCommand,
    ModelOverlayDriftResult,
    ModelStoreDocument,
)
from omnimarket.nodes.node_overlay_drift_effect.protocols import StoreDocumentsError
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_overlay_drift_effect.overlay_drift_support import World

pytestmark = pytest.mark.unit

RESPONDERS = "delegation_check_responders"
GOOD = {
    "schema_version": 1,
    "responders": [
        {"tier": "local", "base_url": "http://127.0.0.1:8000"},
        {"tier": "openrouter"},
        {"tier": "claude"},
    ],
}
BAD = {
    "schema_version": 1,
    "responders": [
        {"tier": "local", "base_url": "http://127.0.0.1:8000"},
        {"tier": "openrouter"},
        {"tier": "claude_api"},
    ],
}


class FakeReader:
    def __init__(self, records: Mapping[str, Mapping[str, object]]) -> None:
        self.records = records
        self.refreshed = 0

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        return self.records.get(overlay_id)

    async def refresh(self) -> None:
        self.refreshed += 1


class FakeStore:
    def __init__(self, *documents: ModelStoreDocument, fail: str = "") -> None:
        self._documents = documents
        self._fail = fail

    def documents(self) -> tuple[ModelStoreDocument, ...]:
        if self._fail:
            raise StoreDocumentsError(self._fail)
        return self._documents


def _model() -> str:
    return declared_document_models()[RESPONDERS]


def _document(body: Mapping[str, object]) -> ModelStoreDocument:
    store = StoreDocuments(
        FakeReader({RESPONDERS: {"document": body}}), {RESPONDERS: _model()}
    )
    (document,) = store.documents()
    return document


def _read(
    tmp_path: Path, store: FakeStore | None
) -> tuple[ModelOverlayDriftResult, InMemoryLedger]:
    ledger = InMemoryLedger()
    result = (
        World("memory", tmp_path)
        .handler(ledger, store=store)
        .handle(ModelOverlayDriftCommand(correlation_id="c-1"))
    )
    return result, ledger


def test_declared_models_name_the_responders_model() -> None:
    models = declared_document_models()
    assert models[RESPONDERS].endswith(":ModelDelegationCheckRespondersOverlay")
    assert SETTABLE_CONTRACT.is_file()


def test_good_store_document_reads_working(tmp_path: Path) -> None:
    result, _ = _read(tmp_path, FakeStore(_document(GOOD)))
    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.counts.store_checked == 1
    assert result.counts.store_rejected == 0
    assert result.row is not None
    assert "store_rejected=0" in result.row


def test_bad_store_document_reads_not_working_and_names_the_field(
    tmp_path: Path,
) -> None:
    result, _ = _read(tmp_path, FakeStore(_document(BAD)))
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.counts.store_rejected == 1
    (check,) = result.store_failing
    assert check.overlay_id == RESPONDERS
    assert check.fields == ("responders.2.tier",)
    assert "store_rejected-1" in result.reasons
    assert result.row is not None
    assert "claude_api" not in result.row
    assert f"store_failing={RESPONDERS}:rejected:responders.2.tier" in result.row


def test_unreadable_store_reads_unknown(tmp_path: Path) -> None:
    result, _ = _read(tmp_path, FakeStore(fail="KafkaError"))
    assert result.verdict is EnumReadingVerdict.UNKNOWN
    assert "store-unreadable-kafkaerror" in result.reasons


def test_no_store_leaves_the_reading_as_before(tmp_path: Path) -> None:
    result, _ = _read(tmp_path, None)
    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.counts.store_checked == 0


def test_overlay_the_store_does_not_hold_is_not_judged() -> None:
    store = StoreDocuments(FakeReader({}), {RESPONDERS: _model()})
    assert store.documents() == ()


def test_record_without_a_document_is_a_typed_failure() -> None:
    store = StoreDocuments(FakeReader({RESPONDERS: {}}), {RESPONDERS: _model()})
    with pytest.raises(StoreDocumentsError):
        store.documents()
