# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, policy and verdict of the test duration record check (OMN-23560)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, model_validator


class EnumTestDurationRecordOperation(StrEnum):
    #: Refuse an added test file the record does not hold.
    CHECK = "check"
    #: Time the named files and write their entries into the record.
    RECORD = "record"
    #: Name the first commit of a push that takes the unrecorded count to the limit (OMN-23537).
    FRESHNESS = "freshness"


class EnumTestDurationRecordShape(StrEnum):
    #: A JSON object of test file to seconds.
    FILE_SECONDS = "file_seconds"
    #: A JSON object with ``schema`` 1 and a ``tests`` map of test id to seconds.
    TEST_ID_SECONDS = "test_id_seconds"


class ModelTestDurationRecordPolicy(BaseModel):
    """Every setting of the check, read from a policy file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    record_shape: EnumTestDurationRecordShape = EnumTestDurationRecordShape.FILE_SECONDS
    record_path: str = Field(min_length=1)
    #: Per-file entry directory; the ``file_seconds`` shape only.
    record_dir: str | None = Field(default=None, min_length=1)
    max_unrecorded_files: int = Field(ge=1)
    #: When set, the limit is the larger of ``max_unrecorded_files`` and test files // this.
    unrecorded_share_divisor: int | None = Field(default=None, ge=1)
    #: Freshness turns red at this fraction of the limit, rounded up.
    warn_numerator: int = Field(default=1, ge=1)
    warn_denominator: int = Field(default=1, ge=1)
    tests_dir: str = Field(min_length=1)
    test_file_patterns: tuple[str, ...] = Field(min_length=1)
    norecurse_patterns: tuple[str, ...]
    record_command: str = Field(min_length=1)
    measure_command: tuple[str, ...] = Field(min_length=1)
    decimals: int = Field(ge=0)
    min_seconds: float = Field(ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> ModelTestDurationRecordPolicy:
        if self.warn_numerator > self.warn_denominator:
            raise ValueError("the warn fraction is above the limit")
        if (
            self.record_shape is EnumTestDurationRecordShape.TEST_ID_SECONDS
            and self.record_dir is not None
        ):
            raise ValueError("record_dir applies to the file_seconds shape only")
        return self

    def record_entries(self, document: object) -> dict[str, float] | None:
        """Return the entries of a parsed record, or ``None`` when it has another shape."""
        if not isinstance(document, dict):
            return None
        if self.record_shape is EnumTestDurationRecordShape.FILE_SECONDS:
            return document
        tests = document.get("tests")
        if document.get("schema") != 1 or not isinstance(tests, dict):
            return None
        return tests

    def limit(self, test_files: int) -> int:
        """Return the unrecorded-file limit for a tree of ``test_files`` test files."""
        if self.unrecorded_share_divisor is None:
            return self.max_unrecorded_files
        return max(
            self.max_unrecorded_files, test_files // self.unrecorded_share_divisor
        )

    def warn_count(self, limit: int) -> int:
        """Return the unrecorded count at which freshness turns red."""
        return -(-limit * self.warn_numerator // self.warn_denominator)


class ModelTestDurationRecordCheckRequest(BaseModel):
    """One change to check, or files to record.

    ``added_files`` is what the change adds (the caller reads it from git); for
    ``record`` it names the files to time and may not be empty.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo_root: str = Field(min_length=1)
    added_files: tuple[str, ...] = ()
    operation: EnumTestDurationRecordOperation = EnumTestDurationRecordOperation.CHECK
    #: ``record`` only: write one entry file under ``record_dir`` instead of editing the shared
    #: list, so two changes that each add a test file never conflict in the list (OMN-23537).
    sidecar: bool = False
    #: ``freshness`` only: the commits of the push, oldest first, and the tip before the push.
    commits: tuple[str, ...] = ()
    before_sha: str | None = None
    #: A policy file to judge by instead of the node's own; relative to ``repo_root``.
    policy_path: str | None = Field(default=None, min_length=1)
    #: ``freshness`` only: overrides the policy limit (the lab proof plants a small limit).
    limit: int | None = Field(default=None, ge=1)


class ModelTestDurationRecordCheckResult(BaseModel):
    """The verdict: admitted, the files it refused or recorded, and the lines to print."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    admitted: bool
    exit_code: int
    added_test_files: int
    unrecorded: tuple[str, ...]
    recorded: tuple[str, ...]
    output_lines: tuple[str, ...]
    #: ``freshness`` only: the commit that took the unrecorded count to the limit, when one did.
    crossing_commit: str | None = None
