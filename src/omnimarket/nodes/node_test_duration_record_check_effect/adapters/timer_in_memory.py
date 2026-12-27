# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An in-memory timer for tests: it returns the seconds it was given per file."""

from __future__ import annotations

from ..models.model_test_duration_record_check import ModelTestDurationRecordPolicy


class TimerInMemory:
    """Returns the seconds it was constructed with for a file, or ``None`` when absent."""

    def __init__(self, seconds: dict[str, float]) -> None:
        self._seconds = seconds

    def measure(
        self,
        repo_root: str,
        test_file: str,
        policy: ModelTestDurationRecordPolicy | None = None,
    ) -> float | None:
        """Return the seconds for ``test_file``, or ``None`` when it has no entry."""
        return self._seconds.get(test_file)

    def measure_tests(
        self,
        repo_root: str,
        test_file: str,
        policy: ModelTestDurationRecordPolicy | None = None,
    ) -> dict[str, float] | None:
        """Return the entries keyed by a test id of ``test_file``, or ``None`` when none is."""
        prefix = test_file + "::"
        tests = {k: v for k, v in self._seconds.items() if k.startswith(prefix)}
        return tests or None
