# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The selector weighs a test file by the same record the shard planner uses (OMN-26620).

The planner (``scripts/ci/merge_test_durations.py read_record``) reads
``config/test_file_durations.json`` and the per-file entries under
``config/test_file_durations.d/`` (OMN-23537), the main file winning. The
selector read only the main file, so every test file recorded only in its own
entry cost the untimed charge: on omnimarket#7450 that put a contract-only
change at 1801.96 s against the 1800 s bound and broke the narrowed path.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_test_selection_selector_compute.adapters.source_durations_record import (
    SourceDurationsRecord,
)

pytestmark = pytest.mark.unit

_RECORD = "config/test_file_durations.json"


def _write(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def test_a_file_recorded_only_in_its_own_entry_is_timed(tmp_path: Path) -> None:
    _write(tmp_path / _RECORD, {"tests/test_a.py": 1.0})
    _write(
        tmp_path / "config/test_file_durations.d/tests__test_b.json",
        {"tests/test_b.py": 2.5},
    )
    assert SourceDurationsRecord().read(str(tmp_path), _RECORD) == {
        "tests/test_a.py": 1.0,
        "tests/test_b.py": 2.5,
    }


def test_the_main_record_wins_over_a_per_file_entry(tmp_path: Path) -> None:
    _write(tmp_path / _RECORD, {"tests/test_a.py": 1.0})
    _write(
        tmp_path / "config/test_file_durations.d/tests__test_a.json",
        {"tests/test_a.py": 9.0},
    )
    assert SourceDurationsRecord().read(str(tmp_path), _RECORD) == {
        "tests/test_a.py": 1.0
    }


def test_an_unreadable_per_file_entry_leaves_the_weight_unknown(
    tmp_path: Path,
) -> None:
    _write(tmp_path / _RECORD, {"tests/test_a.py": 1.0})
    broken = tmp_path / "config/test_file_durations.d/tests__test_b.json"
    broken.parent.mkdir(parents=True)
    broken.write_text("{not json", encoding="utf-8")
    assert SourceDurationsRecord().read(str(tmp_path), _RECORD) is None


def test_no_main_record_still_leaves_the_weight_unknown(tmp_path: Path) -> None:
    _write(
        tmp_path / "config/test_file_durations.d/tests__test_b.json",
        {"tests/test_b.py": 2.5},
    )
    assert SourceDurationsRecord().read(str(tmp_path), _RECORD) is None
