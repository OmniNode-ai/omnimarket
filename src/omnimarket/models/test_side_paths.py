# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one definition in this repository of which changed paths are the tests' side (OMN-25969).

The two patterns are the hosted gate's ``TEST_SIDE`` and ``TEST_RECORDS`` (omnibase_core
``.github/workflows/receipt-gate.yml``), character for character. A diff is tests-only when
every path is test-side, a duration record or a cited ticket contract, and at least one path is
test-side: a record never counts as a test on its own.
"""

from __future__ import annotations

import re
from typing import Final

TEST_SIDE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^tests?/|/tests?/|(^|/)conftest\.py$|(^|/)test_[^/]*\.py$|_test\.py$"
)
# Per-test duration records (OMN-23560) are bookkeeping for the tests, not product.
TEST_RECORDS_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^config/test_file_durations\.d/[^/]+\.json$"
)


def is_test_side_path(path: str) -> bool:
    """A test, a conftest, or a fixture under a test directory."""
    return TEST_SIDE_PATTERN.search(path) is not None


def is_test_record_path(path: str) -> bool:
    """A per-test duration record."""
    return TEST_RECORDS_PATTERN.search(path) is not None
