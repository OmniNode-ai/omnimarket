# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host's archive root is a store setting the retention readers read before the environment (OMN-28081).

The store's row is ``archive_roots.{host}`` of the ``node_retention_cleanup`` overlay, read from the host's snapshot of the
store. A host the store holds no row for keeps the environment value, so no host changes until a row is set for it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
)
from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    RetentionCleanupArchive,
)
from omnimarket.nodes.node_retention_cleanup.handlers.archive_root_setting import (
    stored_archive_root,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_file_retention import (
    load_file_policy,
)
from omnimarket.nodes.node_retention_cleanup.models.model_retention_cleanup_overlay import (
    ModelRetentionCleanupOverlay,
)

pytestmark = pytest.mark.unit

ENV_NAME = "ONEX_RETENTION_ARCHIVE_ROOT"
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _snapshot(home: Path, roots: dict[str, str]) -> None:
    policy = load_file_policy()
    document = {"schema_version": 1, "archive_roots": roots}
    FileOverlaySnapshot(home / policy.store_snapshot_relpath).write(
        ModelOverlayStoreRecord(
            overlay_id="node_retention_cleanup",
            digest=document_digest(document),
            document=document,
            source_ref="node_retention_cleanup@test",
            loaded_by="test",
            loaded_at=NOW,
        ),
        written_at=NOW,
    )


def test_archive_root_store_row_is_read_for_the_host(tmp_path: Path) -> None:
    _snapshot(tmp_path, {"host-a": "/volume/archive"})
    policy = load_file_policy()
    assert stored_archive_root("host-a", policy, tmp_path) == "/volume/archive"


def test_archive_root_store_without_a_row_or_a_snapshot_holds_nothing(
    tmp_path: Path,
) -> None:
    policy = load_file_policy()
    assert stored_archive_root("host-a", policy, tmp_path) == ""
    _snapshot(tmp_path, {"host-a": "/volume/archive"})
    assert stored_archive_root("host-b", policy, tmp_path) == ""


def test_archive_root_store_refuses_a_snapshot_that_does_not_match_its_stamp(
    tmp_path: Path,
) -> None:
    _snapshot(tmp_path, {"host-a": "/volume/archive"})
    policy = load_file_policy()
    path = FileOverlaySnapshot(tmp_path / policy.store_snapshot_relpath).path_of(
        "node_retention_cleanup"
    )
    path.write_text("archive_roots: {host-a: /elsewhere}\n", encoding="utf-8")
    with pytest.raises(StoreSnapshotUnusableError):
        stored_archive_root("host-a", policy, tmp_path)


def test_archive_root_store_relative_and_dotted_paths_are_refused() -> None:
    for bad in ("relative/archive", "/volume/../etc", "/volume//archive", "/volume/"):
        with pytest.raises(ValidationError):
            ModelRetentionCleanupOverlay(archive_roots={"host-a": bad})


def test_archive_root_store_host_retention_archive_reads_the_store_row_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    archive = tmp_path / "volume" / "archive"
    archive.mkdir(parents=True)
    from_env = tmp_path / "from-env"
    from_env.mkdir()
    _snapshot(tmp_path, {"host-a": str(archive)})
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(ENV_NAME, str(from_env))
    assert RetentionCleanupArchive().root("host-a") == archive
    assert RetentionCleanupArchive().root("host-b") == from_env
    monkeypatch.delenv(ENV_NAME)
    assert RetentionCleanupArchive().root("host-b") is None
