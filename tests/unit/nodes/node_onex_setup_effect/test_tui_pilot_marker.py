# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every Textual pilot test in this folder carries the ``tui_pilot`` marker.

The pilot tests wait on the wall clock and read the screen after a pause. On a
loaded shared runner one of them fails in nearly every run when they share a
shard with the rest of the suite, so the 20 Tests shards deselect ``tui_pilot``
and one job (``TUI Pilot Tests``) runs them with few workers. A pilot test
file that lacks the marker would fall back into the shards, so this check
refuses it: it collects the folder and compares the marked files with the
files that drive a Pilot.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.nodes.node_onex_setup_effect.conftest import (
    pilot_test_files,
    uses_pilot,
)

pytestmark = pytest.mark.unit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]


def _collected_files(marker_expression: str) -> set[str]:
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(HERE),
            "--collect-only",
            "-q",
            "-m",
            marker_expression,
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
            "--no-cov",
            "-n",
            "0",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode in (0, 5), done.stdout + done.stderr
    return {
        line.split("::", 1)[0].rsplit("/", 1)[-1]
        for line in done.stdout.splitlines()
        if "::" in line
    }


def test_the_detector_finds_pilot_files() -> None:
    files = pilot_test_files()
    assert "test_onex_tui_timing_omn26611.py" in {path.name for path in files}
    assert len(files) > 100, "the folder drives a Pilot in most of its files"


def test_the_detector_reads_code_not_prose(tmp_path: Path) -> None:
    prose = tmp_path / "test_prose.py"
    prose.write_text(
        '"""run_test and Pilot are named here only."""\n\ndef test_a():\n    pass\n'
    )
    code = tmp_path / "test_code.py"
    code.write_text(
        "async def test_a(app):\n    async with app.run_test() as pilot:\n        await pilot.pause()\n"
    )
    assert uses_pilot(prose) is False
    assert uses_pilot(code) is True


def test_every_pilot_test_file_is_marked() -> None:
    expected = {path.name for path in pilot_test_files()}
    marked = _collected_files("tui_pilot")
    assert expected - marked == set(), (
        "a pilot test file is missing the tui_pilot marker"
    )


def test_no_other_file_is_marked() -> None:
    expected = {path.name for path in pilot_test_files()}
    marked = _collected_files("tui_pilot")
    assert marked - expected == set()


def test_the_shards_deselect_every_pilot_test_file() -> None:
    shard_files = _collected_files("not kafka and not release_proof and not tui_pilot")
    expected = {path.name for path in pilot_test_files()}
    assert shard_files & expected == set()
