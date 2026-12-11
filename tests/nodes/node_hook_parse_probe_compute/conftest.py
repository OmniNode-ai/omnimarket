# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A short temp root for the hook parse probe tests.

The rendered probe cuts a reason at 160 characters, and several expected lines name
the marketplace directory under the test's temp root. pytest's own ``tmp_path`` sits
under a base whose length depends on the runner (user, temp dir, run counter, xdist
worker), so the same test passed on one host and was cut by a character on another.
"""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def tmp_path() -> Iterator[Path]:
    root = Path(tempfile.mkdtemp(prefix="hp", dir="/tmp"))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)
