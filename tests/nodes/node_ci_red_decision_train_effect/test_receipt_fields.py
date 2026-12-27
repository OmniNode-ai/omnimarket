# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: the receipt names what was trained, on what, and what it cost."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.nodes.node_ci_red_decision_train_effect.train_support import (
    RecordedBackend,
    handler_with,
    request,
    sha256_file,
)

pytestmark = pytest.mark.unit


async def test_train_receipt_names_every_field(tmp_path: Path) -> None:
    handler = handler_with(RecordedBackend(ticks=(100.0, 142.5)))
    receipt = await handler.handle(request(tmp_path))

    dataset = tmp_path / "dataset"
    assert receipt.ok
    assert receipt.base_model == "example/base-4b"
    assert receipt.base_model_revision == "0" * 40
    assert receipt.library_version == "2026.12.1"
    assert receipt.dataset_hashes == {
        "manifest": sha256_file(dataset / "manifest.json"),
        "train": sha256_file(dataset / "train.jsonl"),
        "calibration": sha256_file(dataset / "calibration.jsonl"),
        "held_out": sha256_file(dataset / "held_out.jsonl"),
    }
    assert receipt.seed == 3407
    assert receipt.wall_seconds == 42.5
    assert receipt.peak_mib == 14000
    assert receipt.examples_per_second == 2.0
    assert receipt.adapter_sha256 is not None
    assert len(receipt.adapter_sha256) == 64


async def test_peak_above_the_cap_is_not_ok(tmp_path: Path) -> None:
    receipt = await handler_with(RecordedBackend(peak_mib=20001)).handle(
        request(tmp_path)
    )
    assert (receipt.ok, receipt.reason) == (False, "peak_memory_above_cap")
    assert receipt.peak_mib == 20001
