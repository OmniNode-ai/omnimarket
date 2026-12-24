# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk watermark takes its hosts and watched volumes from the store before its pinned bootstrap file (OMN-28081)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.overlay_store.snapshot_root import FileOverlaySnapshot
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    NODE_NAME,
    WatermarkRefusalError,
    load_overlay,
)

pytestmark = pytest.mark.unit

STORE_RELPATH = ".local/state/onex/overlay-store"
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def _document(paths: list[str]) -> dict[str, object]:
    return {
        "hosts": [
            {
                "name": "host-a",
                "scheduler": "systemd-user",
                "reading_file": "$HOME/.local/state/onex/lab-disk-watermark/host-a.json",
                "admission_floor_gb": 10,
                "volumes": [
                    {"path": path, "warn_percent": 80, "page_percent": 85}
                    for path in paths
                ],
            }
        ]
    }


def _store(home: Path, document: dict[str, object]) -> FileOverlaySnapshot:
    snapshot = FileOverlaySnapshot(home / STORE_RELPATH)
    snapshot.write(
        ModelOverlayStoreRecord(
            overlay_id=NODE_NAME,
            digest=document_digest(document),
            document=document,
            source_ref=f"{NODE_NAME}@test",
            loaded_by="test",
            loaded_at=NOW,
        ),
        written_at=NOW,
    )
    return snapshot


def _pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paths: list[str]) -> None:
    pinned = tmp_path / "pinned" / "overlay.yaml"
    pinned.parent.mkdir(parents=True)
    pinned.write_text(yaml.safe_dump(_document(paths)), encoding="utf-8")
    monkeypatch.setenv("ONEX_LAB_DISK_WATERMARK_OVERLAY", str(pinned))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _volumes() -> list[str]:
    return [volume.path for volume in load_overlay().hosts[0].volumes]


def test_watermark_store_first_snapshot_wins_over_the_pinned_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin(tmp_path, monkeypatch, ["/", "/data"])
    _store(tmp_path / "home", _document(["/", "/data", "/volume"]))
    assert _volumes() == ["/", "/data", "/volume"]


def test_watermark_store_first_pinned_file_answers_when_the_store_holds_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin(tmp_path, monkeypatch, ["/", "/data"])
    assert _volumes() == ["/", "/data"]


def test_watermark_store_first_refuses_a_snapshot_that_does_not_match_its_stamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _pin(tmp_path, monkeypatch, ["/", "/data"])
    snapshot = _store(tmp_path / "home", _document(["/", "/volume"]))
    snapshot.path_of(NODE_NAME).write_text("hosts: []\n", encoding="utf-8")
    with pytest.raises(WatermarkRefusalError):
        load_overlay()
