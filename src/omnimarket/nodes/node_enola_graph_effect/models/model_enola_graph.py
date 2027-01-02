# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings, request and typed result of one Enola reading (OMN-27611)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.enola_graph import ModelEnolaPartReading

EnolaFindingType = Literal[
    "CONTRACT_HANDLER_GONE",
    "HANDLER_WITHOUT_CONTRACT",
    "HANDLER_WITHOUT_TEST",
    "CODE_UNREACHED",
    "CODE_TESTS_ONLY",
    "DISPATCH_TARGET_UNKNOWN",
    "SIGNATURE_BREAKS_CALLER",
]
_SHA256 = r"^[0-9a-f]{64}$"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelEnolaRelease(_Frozen):
    """The one build this node runs: a published wheel, or one built from one
    public commit. Another build is refused, and half of either record is
    refused with it."""

    version: str = Field(min_length=1)
    extractor_version: str = Field(min_length=1)
    commit: str = Field(
        default="",
        pattern=r"^(?:[0-9a-f]{40})?$",
        description="The full id of the public commit the build was made from.",
    )
    wheel_sha256: str = Field(
        default="",
        pattern=r"^(?:[0-9a-f]{64})?$",
        description="As the index publishes it.",
    )
    wheel_member: str = Field(default="", description="The binary inside the wheel.")
    binary_sha256: str = Field(pattern=_SHA256)
    output_dir: str = Field(min_length=1, description="Where the tool writes.")

    @model_validator(mode="after")
    def _whole_record(self) -> ModelEnolaRelease:
        held = [
            name
            for name, value in (
                ("wheel_sha256", self.wheel_sha256),
                ("wheel_member", self.wheel_member),
            )
            if value
        ]
        if self.commit:
            if held:
                raise ValueError(
                    f"a build from commit {self.commit} carries no wheel field: {held}"
                )
            return self
        if not held:
            raise ValueError(
                "a release is a published wheel or a build from a public commit; "
                "this record is neither"
            )
        if len(held) == 1:
            raise ValueError(
                f"half a wheel record: {held[0]} is set and the other wheel field is not"
            )
        return self


class ModelEnolaLimits(_Frozen):
    cpu_percent: int = Field(ge=10, description="100 is one CPU.")
    memory_mb: int = Field(ge=256)
    timeout_seconds: int = Field(ge=1)
    max_findings: int = Field(ge=1, description="Per finding type.")
    max_unknowns: int = Field(ge=0, description="Per finding type.")
    max_call_hints: int = Field(ge=1, description="The call hints the answer lists.")


class ModelEnolaRepo(_Frozen):
    """One repository the node may read, from committed objects of a local clone."""

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    clone: str = Field(min_length=1)
    root_package: str = Field(pattern=r"^[A-Za-z0-9_]+$")
    source_prefix: str = Field(min_length=1, description="e.g. src/")
    omit_paths: tuple[str, ...] = Field(
        description="Files left out of the copy because they stop the tool resolving imports."
    )
    ref: str = Field(min_length=1, description="Its default branch in the clone.")
    used_by: tuple[str, ...] = Field(
        description="Declared repositories searched for uses before a claim of no use."
    )


class ModelEnolaSettings(_Frozen):
    release: ModelEnolaRelease
    limits: ModelEnolaLimits
    wheel_url: str = Field(
        default="",
        pattern=r"^(?:https://.+)?$",
        description="Any source: the digest decides. A build from a commit is never fetched.",
    )
    tool_dir: str = Field(min_length=1)
    work_dir: str = Field(min_length=1)
    repos: tuple[ModelEnolaRepo, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _users_are_declared(self) -> ModelEnolaSettings:
        names = {repo.name for repo in self.repos}
        for repo in self.repos:
            missing = set(repo.used_by) - names
            if missing:
                raise ValueError(f"{repo.name} is used by undeclared {sorted(missing)}")
        return self


class ModelEnolaGraphRequest(_Frozen):
    """Read one repository at one commit. ``base`` adds the changed signatures.

    A ref is resolved in the clone and the result names the commit that was read.
    """

    correlation_id: str = Field(min_length=1)
    repo: str = Field(min_length=1)
    ref: str = Field(min_length=1, pattern=r"^[^-].*$")
    base: str | None = Field(default=None, pattern=r"^[^-].*$")
    part_files: tuple[str, ...] = Field(
        default=(),
        description="Also say where the first-party names these files import are defined.",
    )


class ModelEnolaPlace(_Frozen):
    path: str
    line: int = Field(ge=1)
    note: str = ""


class ModelEnolaFinding(_Frozen):
    """One claim. ``unknown_reason`` is set when the graph could not settle it."""

    finding_type: EnolaFindingType
    repo: str
    file_path: str
    line: int = Field(ge=1)
    symbol: str
    detail: str
    evidence: tuple[ModelEnolaPlace, ...] = ()
    unknown_reason: str | None = None


class ModelEnolaCallHint(_Frozen):
    """A link of kind calls whose target is a class: a hint, never a proven
    call. The kind of the target comes from the graph's own row."""

    repo: str
    symbol: str = Field(description="The class the row points at.")
    caller: str
    file_path: str
    line: int = Field(ge=1)
    note: str


class ModelEnolaCoverage(_Frozen):
    """What the graph held, so an empty list is never read as a clean one."""

    facts: int = 0
    symbols: int = 0
    contracts_with_handlers: int = 0
    handler_references: int = 0
    handler_references_resolved: int = 0
    dispatch_tables: int = 0
    files_seen: int = 0
    files_parsed: int = 0


class ModelEnolaGraphResult(_Frozen):
    correlation_id: str
    status: Literal["completed", "refused", "failed"]
    reason: str = ""
    repo: str = ""
    sha: str = ""
    base_sha: str | None = None
    tool_version: str = ""
    extractor_version: str = ""
    binary_sha256: str = ""
    snapshot_id: str = ""
    seconds: float = 0.0
    coverage: ModelEnolaCoverage = ModelEnolaCoverage()
    totals: dict[str, int] = Field(
        default_factory=dict, description="Findings per type before the limit."
    )
    unknown_totals: dict[str, int] = Field(default_factory=dict)
    findings: tuple[ModelEnolaFinding, ...] = ()
    unknowns: tuple[ModelEnolaFinding, ...] = ()
    call_hints: tuple[ModelEnolaCallHint, ...] = ()
    call_hint_total: int = Field(default=0, description="Call hints before the limit.")
    part_reading: ModelEnolaPartReading | None = Field(
        default=None, description="Set when the request named part_files."
    )
