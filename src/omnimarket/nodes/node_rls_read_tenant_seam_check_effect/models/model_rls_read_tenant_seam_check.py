# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request, result and policy of the statement rule (OMN-15797)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelOpenStatement(BaseModel):
    """One statement that does not yet name the customer, and who owns it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    path: str
    scope: str
    verb: str
    table: str
    count: int = Field(ge=1)
    owner: str = Field(pattern=r"^OMN-\d+$")

    @property
    def key(self) -> tuple[str, str, str, str, str]:
        return (self.repo, self.path, self.scope, self.verb, self.table)


class ModelStatementPolicy(BaseModel):
    """The node's ``policy.yaml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    installed_packages: dict[str, str]
    repository_sources: dict[str, str]
    open_statements: tuple[ModelOpenStatement, ...]


class ModelRlsReadTenantSeamCheckRequest(BaseModel):
    """Which trees to read. This repository and the installed packages are always read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo_root: str
    repositories: dict[str, str] = Field(
        default_factory=dict, description="Name to checkout path of another repository."
    )


class ModelRlsReadTenantSeamCheckResult(BaseModel):
    """What the statement rule found."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    open_lines: tuple[str, ...] = ()
    new: tuple[str, ...] = ()
    stale: tuple[str, ...] = ()
    not_read: tuple[str, ...] = ()
