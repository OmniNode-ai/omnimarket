# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host table comparison reads the settings store's record against the copy this host has loaded (OMN-27592).

Each side is a revision and a document digest. The frozen overlay-repository file is no side of the comparison:
an overlay that still declares it loads, and nothing opens it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.model_host_table_copies_drift import (
    ModelCopyVersion,
    ModelHostTableDriftCommand,
    ModelHostTableDriftResult,
)
from omnimarket.models.model_reading import EnumReadingVerdict
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_host_table_copies_drift_compute.adapters.copy_source import (
    HostCopySource,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.handlers.handler_host_table_copies_drift import (
    HandlerHostTableCopiesDrift,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.overlay import (
    COMPARED_OVERLAY_ID,
    ModelHostTableCopiesDriftOverlay,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.protocols import (
    LOADED_COPY,
    STORE_RECORD,
    CopyReadError,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_host_table_copies_drift_compute.drift_support import (
    HOST,
    InMemoryCopySource,
    overlay,
    overlay_document,
)
from tests.unit.nodes.node_overlay_store.test_snapshot_bus_lane import (
    _overlay as reader_overlay,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 7, 6, 40, tzinfo=UTC)
NEW = ModelCopyVersion(revision=7, digest="a" * 64)
OLD = ModelCopyVersion(revision=6, digest="b" * 64)


def _run(
    record: ModelCopyVersion | None,
    loaded: ModelCopyVersion | None,
    ledger: InMemoryLedger | None = None,
) -> ModelHostTableDriftResult:
    versions = {STORE_RECORD: record, LOADED_COPY: loaded}
    source = InMemoryCopySource({k: v for k, v in versions.items() if v is not None})
    return HandlerHostTableCopiesDrift(
        overlay=overlay(),
        host=HOST,
        source=source,
        appender=ledger,
        clock=lambda: NOW,
    ).handle(ModelHostTableDriftCommand(correlation_id="c", write=ledger is not None))


def _fields(result: ModelHostTableDriftResult) -> dict[str, dict[str, str]]:
    return {
        item.field: {value.copy_name: value.value for value in item.values}
        for item in result.differences
        if item.host == HOST
    }


def test_a_loaded_copy_at_the_record_revision_and_digest_is_working() -> None:
    result = _run(NEW, NEW)
    assert result.verdict is EnumReadingVerdict.WORKING
    assert result.copies == (STORE_RECORD, LOADED_COPY)
    assert (result.record, result.loaded) == (NEW, NEW)
    assert result.hosts_compared == 1
    assert result.differing_hosts == 0
    assert result.differences == ()


def test_a_host_holding_an_older_version_is_not_working_naming_both_sides() -> None:
    ledger = InMemoryLedger()
    result = _run(NEW, OLD, ledger)
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert result.differing_hosts == 1
    assert _fields(result) == {
        "revision": {STORE_RECORD: "7", LOADED_COPY: "6"},
        "digest": {STORE_RECORD: "a" * 64, LOADED_COPY: "b" * 64},
    }
    (row,) = ledger.lines
    for cell in (
        f"host={HOST}",
        "record_revision=7",
        "loaded_revision=6",
        "record_digest=" + "a" * 24,
        "loaded_digest=" + "b" * 24,
    ):
        assert cell in row


def test_the_same_document_at_another_revision_is_not_working() -> None:
    result = _run(NEW, ModelCopyVersion(revision=6, digest=NEW.digest))
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert list(_fields(result)) == ["revision"]


@pytest.mark.parametrize(("record", "loaded"), [(None, NEW), (NEW, None)])
def test_a_side_that_cannot_be_read_is_unknown(
    record: ModelCopyVersion | None, loaded: ModelCopyVersion | None
) -> None:
    result = _run(record, loaded)
    assert result.verdict is EnumReadingVerdict.UNKNOWN
    assert result.reasons[0].startswith("copy-unreadable-")


def test_an_unrecorded_revision_with_an_equal_digest_is_unknown_not_working() -> None:
    result = _run(NEW, ModelCopyVersion(revision=None, digest=NEW.digest))
    assert result.verdict is EnumReadingVerdict.UNKNOWN


def test_an_unrecorded_revision_with_another_digest_is_still_not_working() -> None:
    result = _run(NEW, ModelCopyVersion(revision=None, digest=OLD.digest))
    assert result.verdict is EnumReadingVerdict.NOT_WORKING
    assert list(_fields(result)) == ["digest"]


def test_an_overlay_that_still_declares_the_repository_copy_loads_and_drops_it() -> (
    None
):
    document = overlay_document()
    document["copies"] = [{"name": "overlays-repo", "path": "/nonexistent/frozen"}]
    document["table"] = {"hosts_key": "hosts", "name_key": "name"}
    document["absent_token"] = "<absent>"
    document["host_row_field"] = "<host-row>"
    document["intentional_differences"] = []
    loaded = ModelHostTableCopiesDriftOverlay.model_validate(document)
    assert "copies" not in ModelHostTableCopiesDriftOverlay.model_fields
    assert loaded == overlay()


def test_an_overlay_with_an_unknown_key_is_still_refused() -> None:
    document = overlay_document()
    document["surprise"] = 1
    with pytest.raises(ValueError, match="surprise"):
        ModelHostTableCopiesDriftOverlay.model_validate(document)


def test_the_compared_overlay_is_the_lab_host_table() -> None:
    assert COMPARED_OVERLAY_ID == "lab_hosts"


# -- the host source: the store's record and the snapshot this host holds -------------------------

DOCUMENT = {"hosts": [{"name": "host-a", "cap": 3}]}


def _record(revision: int) -> ModelOverlayStoreRecord:
    return ModelOverlayStoreRecord(
        overlay_id="lab_hosts",
        digest=document_digest(DOCUMENT),
        document=DOCUMENT,
        source_ref="lab_hosts@test",
        loaded_by="test",
        loaded_at=NOW,
        revision=revision,
    )


def _host_environ(tmp_path: Path) -> dict[str, str]:
    """A store reader overlay with an in-memory store and a scratch snapshot."""
    document = reader_overlay(
        backend="in_memory",
        snapshot_root=str(tmp_path / "snapshot"),
        host_name_env="EXAMPLE_HOST_NAME",
    ).model_dump(mode="json", exclude_defaults=True)
    target = tmp_path / "roots" / "node_overlay_store_read_effect" / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_text(yaml.safe_dump(document), encoding="utf-8")
    return {
        "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "roots"),
        "EXAMPLE_HOST_NAME": HOST,
    }


def test_the_host_source_reads_the_loaded_revision_and_digest_from_the_snapshot(
    tmp_path: Path,
) -> None:
    environ = _host_environ(tmp_path)
    FileOverlaySnapshot(tmp_path / "snapshot").write(_record(4), written_at=NOW)
    source = HostCopySource(overlay(), environ)
    assert source.version(LOADED_COPY) == ModelCopyVersion(
        revision=4, digest=document_digest(DOCUMENT)
    )


def test_the_host_source_reads_the_record_from_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def read_current(overlay_id: str) -> object:
        assert overlay_id == "lab_hosts"
        return _record(5).model_dump(mode="json")

    monkeypatch.setattr(
        InMemoryOverlayStore, "read_current", staticmethod(read_current)
    )
    source = HostCopySource(overlay(), _host_environ(tmp_path))
    assert source.version(STORE_RECORD) == ModelCopyVersion(
        revision=5, digest=document_digest(DOCUMENT)
    )


def test_the_host_source_refuses_a_missing_record_and_a_missing_snapshot(
    tmp_path: Path,
) -> None:
    source = HostCopySource(overlay(), _host_environ(tmp_path))
    for name in (STORE_RECORD, LOADED_COPY):
        with pytest.raises(CopyReadError, match=name):
            source.version(name)


def test_a_host_with_no_store_reader_overlay_is_a_typed_read_failure(
    tmp_path: Path,
) -> None:
    source = HostCopySource(overlay(), {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)})
    for name in (STORE_RECORD, LOADED_COPY):
        with pytest.raises(CopyReadError, match=name):
            source.version(name)
