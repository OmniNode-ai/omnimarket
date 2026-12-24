# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings, request and typed result of one Enola reading (OMN-27611)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_enola_graph_result import (
    EnolaFindingType,
    ModelEnolaCallers,
    ModelEnolaCallSite,
    ModelEnolaCoverage,
    ModelEnolaFinding,
    ModelEnolaGraphResult,
    ModelEnolaPlace,
)

_SHA256 = r"^[0-9a-f]{64}$"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelEnolaRelease(_Frozen):
    """The one published build this node runs. Another build is refused."""

    version: str = Field(min_length=1)
    extractor_version: str = Field(min_length=1)
    wheel_sha256: str = Field(pattern=_SHA256, description="As the index publishes it.")
    wheel_member: str = Field(min_length=1, description="The binary inside the wheel.")
    binary_sha256: str = Field(pattern=_SHA256)
    output_dir: str = Field(min_length=1, description="Where the tool writes.")


class ModelEnolaLimits(_Frozen):
    cpu_percent: int = Field(ge=10, description="100 is one CPU.")
    memory_mb: int = Field(ge=256)
    timeout_seconds: int = Field(ge=1)
    max_findings: int = Field(
        ge=1, description="Per finding type, and call sites per changed name."
    )
    max_unknowns: int = Field(ge=0, description="Per finding type.")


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
        pattern=r"^https://", description="Any source: the digest decides."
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


__all__: list[str] = [
    "EnolaFindingType",
    "ModelEnolaCallSite",
    "ModelEnolaCallers",
    "ModelEnolaCoverage",
    "ModelEnolaFinding",
    "ModelEnolaGraphRequest",
    "ModelEnolaGraphResult",
    "ModelEnolaLimits",
    "ModelEnolaPlace",
    "ModelEnolaRelease",
    "ModelEnolaRepo",
    "ModelEnolaSettings",
]
