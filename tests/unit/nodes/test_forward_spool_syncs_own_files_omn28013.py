# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28013: the forwarders flush their own files and folders, never the whole file system.

``_Disk`` is what a crash would leave: a file's bytes only once that file was flushed, and a name only once
the folder holding it was flushed. The crash is taken where the caller would go on to rely on the write.
"""

from __future__ import annotations

import json
import os
import stat
import uuid
from pathlib import Path

import pytest

from omnimarket.models.hook_cloud_send.model_hook_cloud_machine import (
    ModelHookCloudReleaseRequest,
    ModelHookCloudReleaseResult,
)
from omnimarket.models.model_hook_cloud_forward import (
    ModelSourceRead,
    ModelSourceRecord,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
    ModelHookCloudCaptureOverlay,
)
from omnimarket.models.overlay_documents.model_hook_cloud_forward_overlay import (
    ModelHookCloudForwardOverlay,
)
from omnimarket.nodes.node_delegation_cloud_forward_effect.handlers.handler_delegation_cloud_forward import (
    HandlerDelegationCloudForward,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    ForwardSpool,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward import (
    HandlerHookCloudForward,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.handlers.handler_hook_cloud_forward_release import (
    HandlerHookCloudForwardRelease,
)

pytestmark = pytest.mark.unit

HOST = "dev-machine.example"
TOPIC = "onex.evt.omniclaude.hook-event.v1"
NOW = 1_800_000_000.0
TENANT = uuid.UUID("11111111-1111-4111-8111-111111111111")


class _Disk:
    """Records every flush, and fails the test on a flush of the whole file system."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.files: set[tuple[int, int]] = set()
        self.folders: dict[int, dict[str, int]] = {}
        real = os.fsync

        def fsync(descriptor: int) -> None:
            real(descriptor)
            info = os.fstat(descriptor)
            if stat.S_ISDIR(info.st_mode):
                self.folders[info.st_ino] = {
                    entry.name: entry.inode() for entry in os.scandir(descriptor)
                }
            else:
                self.files.add((info.st_ino, info.st_size))

        def whole_file_system() -> None:
            raise AssertionError("the whole file system was synced")

        monkeypatch.setattr(os, "fsync", fsync)
        monkeypatch.setattr(os, "sync", whole_file_system)

    def keeps(self, root: Path, path: Path) -> bool:
        """Whether ``path`` under ``root`` would still be there, whole, after a crash now."""
        folder = root
        for name in path.relative_to(root).parts:
            entry = folder / name
            if self.folders.get(folder.stat().st_ino, {}).get(name) != (
                entry.stat().st_ino
            ):
                return False
            folder = entry
        return (path.stat().st_ino, path.stat().st_size) in self.files


def _read(*documents: dict[str, object]) -> ModelSourceRead:
    return ModelSourceRead(
        records=tuple(
            ModelSourceRecord(
                partition=0,
                offset=offset,
                timestamp_ms=0,
                value=json.dumps(document).encode(),
            )
            for offset, document in enumerate(documents)
        ),
        next_offsets={0: len(documents)},
    )


def _event() -> dict[str, object]:
    return {"event_id": str(uuid.uuid4()), "host": HOST}


def _at_offsets_save(
    monkeypatch: pytest.MonkeyPatch, root: Path, disk: _Disk, folder: Path
) -> list[list[bool]]:
    """What a crash would keep of ``folder`` at each save of the broker offsets."""
    seen: list[list[bool]] = []
    save = ForwardSpool.write_offsets

    def write_offsets(spool: ForwardSpool, topic: str, offsets: dict[int, int]) -> None:
        seen.append([disk.keeps(root, path) for path in sorted(folder.glob("*.json"))])
        save(spool, topic, offsets)

    monkeypatch.setattr(ForwardSpool, "write_offsets", write_offsets)
    return seen


def _release(
    spool: ForwardSpool, route: EnumHookCloudRoute
) -> ModelHookCloudReleaseResult:
    return HandlerHookCloudForwardRelease().handle(
        ModelHookCloudReleaseRequest(
            capture=ModelHookCloudCaptureOverlay(route=route),
            forward=ModelHookCloudForwardOverlay(
                source_hosts=(HOST,), grace_seconds=300
            ),
            spool_dir=spool.directory,
            now=NOW,
        )
    )


def test_a_crash_after_intake_keeps_the_held_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    disk = _Disk(monkeypatch)
    spool = ForwardSpool(tmp_path / "spool")
    seen = _at_offsets_save(monkeypatch, tmp_path, disk, spool.held_dir)
    HandlerHookCloudForward(spool).intake(_read(_event(), _event()), TOPIC, (HOST,))
    assert seen == [[True, True]]


def test_a_crash_after_release_keeps_the_rows_in_the_outbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Held by a tick that ended before it flushed them.
    ended = ForwardSpool(tmp_path / "spool")
    ended.ensure()
    ended.hold(0, 0, json.dumps(_event()).encode())
    ended.hold(0, 1, json.dumps(_event()).encode())
    spool = ForwardSpool(tmp_path / "spool")
    disk = _Disk(monkeypatch)
    released = _release(spool, EnumHookCloudRoute.VIA_LAB)
    assert (released.released, released.pruned, released.held) == (2, 0, 0)
    rows = spool.outbox.pending(limit=10)
    assert [disk.keeps(tmp_path, row) for row in rows] == [True, True]
    assert disk.folders[spool.held_dir.stat().st_ino] == {}
    assert disk.keeps(tmp_path, spool.directory / "state.json")


def test_a_crash_after_delegation_intake_keeps_the_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "spool"
    root.mkdir()
    # The entry of the spool's root is made by the host; the intake makes everything below it.
    descriptor = os.open(tmp_path, os.O_RDONLY)
    disk = _Disk(monkeypatch)
    os.fsync(descriptor)
    os.close(descriptor)
    seen = _at_offsets_save(monkeypatch, tmp_path, disk, root / TOPIC / "outbox")
    row = {"envelope_id": str(uuid.uuid4()), "tenant_id": str(TENANT)}
    intake = HandlerDelegationCloudForward().intake(root, _read(row), TOPIC, TENANT)
    assert intake.kept == 1
    assert seen == [[True]]
    assert disk.folders[(root / TOPIC / "held").stat().st_ino] == {}


def test_a_release_before_anything_was_read_has_folders_to_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _Disk(monkeypatch)
    spool = ForwardSpool(tmp_path / "spool")
    released = _release(spool, EnumHookCloudRoute.OFF)
    assert (released.released, released.pruned, released.held) == (0, 0, 0)
