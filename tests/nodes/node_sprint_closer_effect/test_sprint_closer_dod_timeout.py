# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dod_verify process that outruns its timeout is a reading ("dod_verify timed out"), not an activity failure that
Temporal retries: three 900 s attempts per slow ticket spent the whole 6480 s run bound on 2026-12-09."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    DodVerifyCall,
)

pytestmark = pytest.mark.unit


def _fake_python(tmp_path: Path, body: str) -> str:
    script = tmp_path / "fake_python.sh"
    script.write_text(f"#!/bin/sh\n{body}\n")
    script.chmod(0o755)
    return str(script)


def test_a_slow_dod_verify_is_a_missing_reading_not_an_exception(
    tmp_path: Path,
) -> None:
    call = DodVerifyCall(
        home_root=tmp_path, python=_fake_python(tmp_path, "sleep 30"), timeout_seconds=1
    )
    ref, error, checks = call.run("OMN-1")
    assert ref is None
    assert checks == ()
    assert error is not None
    assert "timed out after 1s" in error


def test_a_fast_dod_verify_without_output_still_reads_as_no_result(
    tmp_path: Path,
) -> None:
    """Positive control: the same seam, a process that exits at once, takes the existing no-result path."""
    call = DodVerifyCall(
        home_root=tmp_path,
        python=_fake_python(tmp_path, "echo not json"),
        timeout_seconds=5,
    )
    _ref, error, checks = call.run("OMN-1")
    assert checks == ()
    assert error is not None
    assert "no result" in error
