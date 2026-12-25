# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook parse probe tests run under a short temp root, so the probe's 160-character reason cap never cuts the path an expected line names."""

from __future__ import annotations

from pathlib import Path

MAX_ROOT_LENGTH = 24


def test_the_probe_tests_run_under_a_short_root_whatever_the_pytest_base_temp(
    tmp_path: Path,
) -> None:
    assert len(str(tmp_path)) <= MAX_ROOT_LENGTH, tmp_path


def test_the_short_root_is_a_usable_empty_directory(tmp_path: Path) -> None:
    assert tmp_path.is_dir()
    assert list(tmp_path.iterdir()) == []
