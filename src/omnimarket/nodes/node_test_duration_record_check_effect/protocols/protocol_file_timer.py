# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The seam that times one test file, so the handler can be tested without pytest."""

from __future__ import annotations

from typing import Protocol

from ..models.model_test_duration_record_check import ModelTestDurationRecordPolicy


class ProtocolFileTimer(Protocol):
    """Times one test file and reports its seconds, or ``None`` when it could not be timed."""

    def measure(
        self,
        repo_root: str,
        test_file: str,
        policy: ModelTestDurationRecordPolicy | None = None,
    ) -> float | None:
        """Return the seconds the file's tests took, or ``None`` when they fail or did not run."""

    def measure_tests(
        self,
        repo_root: str,
        test_file: str,
        policy: ModelTestDurationRecordPolicy | None = None,
    ) -> dict[str, float] | None:
        """Return seconds per test id of the file, or ``None`` when they fail or did not run."""
