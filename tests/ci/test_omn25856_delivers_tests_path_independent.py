# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25856 AC36: the queue-load delivers tests do not read the worker's temp path."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_MODULE = (
    "tests/nodes/node_lab_fill_temporal_effect/"
    "test_queue_intake_continuation_delivers.py"
)
#: A made-up name of the shape the public repository rule refuses.
_HOST_SHAPED = "h" + "9" * 3


def test_delivers_tests_pass_under_a_host_shaped_temp_path(tmp_path: Path) -> None:
    base = tmp_path / _HOST_SHAPED / "base"
    base.parent.mkdir()
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            _MODULE,
            "-q",
            "--no-cov",
            "-n",
            "0",
            "-p",
            "no:randomly",
            "-p",
            "no:cacheprovider",
            f"--basetemp={base}",
        ],
        cwd=_ROOT,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True,
        text=True,
        timeout=240,
        check=False,
    )
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
