# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing scope overlay and the caller's result of reading it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ModelPrHandoffLandingScopeOverlay(BaseModel):
    """The document at ``<root>/landing_scope/overlay.yaml``: a generated copy of the landing controller's scope file.

    Each map is the file's own, repository name to the file's value; ``scope_file_sha256`` is the hash of the file's
    bytes. A program writes the record from the file (``--value-from-source`` of the set command). Every key is
    required, so a record that lost one is unreadable and never read as an empty scope.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    out_of_scope: dict[str, str]
    goal_admitted: dict[str, str]
    goal_admitted_bot_branches: dict[str, str]
    scope_file_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("out_of_scope", "goal_admitted", "goal_admitted_bot_branches")
    @classmethod
    def _usable_entries(cls, entries: dict[str, str]) -> dict[str, str]:
        if any(not repo.strip() or repo != repo.strip() for repo in entries):
            raise ValueError(
                "repository names must be non-blank and have no surrounding whitespace"
            )
        if any(not value.strip() for value in entries.values()):
            raise ValueError("every repository entry must have a non-blank value")
        return entries

    def refuses(self, repo: str) -> bool:
        """The landing controller's repository rule: excluded, and not admitted by the landing goal."""
        return repo in self.out_of_scope and repo not in self.goal_admitted


class ModelPrHandoffLandingScopeReading(BaseModel):
    """The scope, or why it could not be read; both None means no scope load."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope: ModelPrHandoffLandingScopeOverlay | None = None
    problem: str | None = None


__all__: list[str] = [
    "ModelPrHandoffLandingScopeOverlay",
    "ModelPrHandoffLandingScopeReading",
]
