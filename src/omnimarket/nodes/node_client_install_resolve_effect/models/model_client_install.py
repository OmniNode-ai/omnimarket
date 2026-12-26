# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed contracts of the client install check (OMN-27909)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field

UNAVAILABLE = "unavailable"
NOT_APPLICABLE = "not_applicable"
NO_REPORT = "no_report"
RUN_RECEIPT_NAME = "run-receipt.json"


class EnumInstallMode(StrEnum):
    RELEASE = "release"
    PULL_REQUEST = "pull_request"
    REPLAY = "replay"


class EnumInstaller(StrEnum):
    PIP = "pip"
    PIPX = "pipx"


class EnumAttemptRole(StrEnum):
    INSTALL = "install"
    CONTROL = "control"
    UNPINNED = "unpinned"


class EnumInstallAnswer(StrEnum):
    PASS = "pass"
    RESUME = "resume"
    LAB_UNIT_MISSING = "lab_unit_missing"
    RECEIPTS_DIR_NOT_EMPTY = "receipts_dir_not_empty"
    TAG_MISMATCH = "tag_mismatch"
    SOURCE_NOT_ANCESTOR = "source_not_ancestor"
    VERSION_MISMATCH = "version_mismatch"
    CANDIDATE_BUILD_FAILED = "candidate_build_failed"
    CANDIDATE_INCOMPLETE = "candidate_incomplete"
    UNEXPECTED_ARTIFACT = "unexpected_artifact"
    CANDIDATE_METADATA_MISMATCH = "candidate_metadata_mismatch"
    PYPI_LOOKUP_FAILED = "pypi_lookup_failed"
    DIGEST_CONFLICT = "digest_conflict"
    PLATFORM_MISMATCH = "platform_mismatch"
    RESOLVER_BOOTSTRAP_FAILED = "resolver_bootstrap_failed"
    RESOLVER_DRIFT = "resolver_drift"
    CANDIDATE_NOT_DISCOVERABLE = "candidate_not_discoverable"
    INSTALL_FAILED = "install_failed"
    INDEX_UNREACHABLE = "index_unreachable"
    WRONG_SELECTION = "wrong_selection"


class ModelReplayExpectation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    expected_version: str
    source_sha: str
    index_cutoff: str
    answer: EnumInstallAnswer
    exit_code: int
    unpinned_selects: str


class ModelInstallCheckConfig(BaseModel):
    """The ``config`` block of this node's contract.yaml."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project_name: str
    index_url: str
    json_url_template: str
    files_origin: str
    interpreters: tuple[str, ...]
    pip_version: str
    pipx_version: str
    platform_sys: str
    platform_machine: str
    repository: str
    package_dir: str
    attempt_timeout_seconds: int
    lookup_timeout_seconds: int
    replays: tuple[ModelReplayExpectation, ...]


class ModelClientInstallRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EnumInstallMode
    correlation_id: UUID = Field(default_factory=uuid4)
    repo_root: str
    home_dir: str
    tag: str = ""
    pyproject_path: str = ""
    dist_dir: str = ""
    receipts_dir: str = ""
    pull_request_number: int | None = None
    source_sha: str = ""
    expected_version: str = ""
    index_cutoff: str = ""
    lab_work_unit_id: str = ""
    lab_work_sha: str = ""


class ModelCandidateFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    sha256: str


class ModelCandidateManifest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    wheel: ModelCandidateFile
    sdist: ModelCandidateFile


class ModelAttemptRecord(BaseModel):
    """One planned install attempt, executed or not."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    interpreter: str
    installer: EnumInstaller
    role: EnumAttemptRole
    executed: bool = True
    not_run_reason: str = ""
    command: tuple[str, ...]
    invocation_id: str
    lab_work_unit_id: str = ""
    lab_work_sha: str = ""
    effective_version: str
    manifest: ModelCandidateManifest
    index_url: str
    configured_pip_version: str
    configured_pipx_version: str
    index_cutoff: str = ""
    source_sha: str = ""
    pull_request_number: int | None = None
    exit_code: int | None = None
    python_full_version: str = UNAVAILABLE
    pip_version: str = UNAVAILABLE
    sys_platform: str = UNAVAILABLE
    platform_machine: str = UNAVAILABLE
    pipx_version: str = NOT_APPLICABLE
    backend: str = NOT_APPLICABLE
    report_path: str = ""
    report_sha256: str = NO_REPORT
    log_path: str = ""
    log_sha256: str = ""
    stderr_tail: str = ""
    verdict: EnumInstallAnswer | None = None
    failed_checks: tuple[EnumInstallAnswer, ...] = ()
    detail: str = ""


class ModelRunReceipt(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    mode: EnumInstallMode
    answer: EnumInstallAnswer
    exit_code: int
    detail: str = ""
    invocation_id: str
    lab_work_unit_id: str = ""
    lab_work_sha: str = ""
    effective_version: str = ""
    manifest: ModelCandidateManifest | None = None
    source_sha: str = ""
    index_cutoff: str = ""
    pull_request_number: int | None = None
    build_exit_code: int | None = None
    stderr_tail: str = ""


class ModelClientInstallResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    answer: EnumInstallAnswer
    exit_code: int
    detail: str = ""
    receipts_dir: str = ""
    run_receipt: ModelRunReceipt | None = None
    attempts: tuple[ModelAttemptRecord, ...] = ()
