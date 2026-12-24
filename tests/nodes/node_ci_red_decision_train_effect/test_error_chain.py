# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: a mismatched dataset hash and a card below the free-memory floor each refuse with a typed reason."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_ci_red_decision_train_effect.train_support import (
    RecordedBackend,
    handler_with,
    request,
)

pytestmark = pytest.mark.unit


async def test_mismatched_manifest_hash_refuses_before_the_trainer(
    tmp_path: Path,
) -> None:
    backend = RecordedBackend()
    receipt = await handler_with(backend).handle(
        request(tmp_path, manifest_sha256="f" * 64)
    )
    assert (receipt.ok, receipt.reason) == (False, "dataset_hash_mismatch")
    assert backend.calls == []


@pytest.mark.parametrize("split", ["train", "calibration", "held_out"])
async def test_split_changed_after_the_manifest_refuses(
    tmp_path: Path, split: str
) -> None:
    command = request(tmp_path)
    path = tmp_path / "dataset" / f"{split}.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + "{}\n", encoding="utf-8")
    backend = RecordedBackend()
    receipt = await handler_with(backend).handle(command)
    assert (receipt.ok, receipt.reason) == (False, "split_hash_mismatch")
    assert backend.calls == []


async def test_missing_manifest_refuses(tmp_path: Path) -> None:
    command = request(tmp_path)
    (tmp_path / "dataset" / "manifest.json").unlink()
    receipt = await handler_with(RecordedBackend()).handle(command)
    assert (receipt.ok, receipt.reason) == (False, "dataset_unreadable")


@pytest.mark.parametrize("operation", ["smoke", "train"])
async def test_below_the_free_memory_floor_refuses(
    tmp_path: Path, operation: str
) -> None:
    backend = RecordedBackend(free_mib=16383)
    receipt = await handler_with(backend).handle(request(tmp_path, operation=operation))
    assert (receipt.ok, receipt.reason) == (False, "free_memory_below_floor")
    assert receipt.gpu_free_mib == 16383
    assert backend.calls == []


async def test_free_memory_at_the_floor_starts(tmp_path: Path) -> None:
    backend = RecordedBackend(free_mib=16384)
    receipt = await handler_with(backend).handle(request(tmp_path))
    assert receipt.ok
    assert backend.calls == ["smoke", "train"]


async def test_unreadable_gpu_refuses(tmp_path: Path) -> None:
    backend = RecordedBackend(free_mib=None)
    receipt = await handler_with(backend).handle(request(tmp_path))
    assert (receipt.ok, receipt.reason) == (False, "gpu_unreadable")
    assert backend.calls == []
