# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and findings for judging declared plugins by their own folder's content (OMN-20266)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class EnumPluginFolderFindingKind(StrEnum):
    PLUGIN_BEHIND = "plugin-behind"
    PLUGIN_MISSING = "plugin-missing"
    PLUGIN_UNREAD = "plugin-unread"


class ModelPluginFolderState(BaseModel):
    """One declared plugin as the host measured it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1, description="plugin@marketplace")
    plugin_folder: str = Field(
        description="the plugin's own folder, relative to its repository root"
    )
    has_integrity_script: bool = Field(
        description="true when an integrity script judges this plugin instead"
    )
    required: bool = Field(description="true when the host must have it installed")
    installed_revision: str | None = Field(
        default=None, min_length=1, description="None when there is no install"
    )
    changed_paths: tuple[str, ...] | None = Field(
        default=None,
        description="repository-relative paths that differ between the installed revision "
        "and the merged tip; None when the difference could not be read",
    )

    @field_validator("plugin_folder")
    @classmethod
    def _own_folder(cls, value: str) -> str:
        folder = value.strip("/")
        if folder in ("", "."):
            raise ValueError(
                "plugin_folder must name a folder below the repository root"
            )
        return folder


class ModelPluginFolderJudgeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    merged_tip: str = Field(
        min_length=1, description="the merged revision compared with"
    )
    plugins: tuple[ModelPluginFolderState, ...]


class ModelPluginFolderFinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    kind: EnumPluginFolderFindingKind
    changed_paths: tuple[str, ...] = ()
    detail: str


class ModelPluginFolderJudgeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    findings: tuple[ModelPluginFolderFinding, ...]
    judged: tuple[str, ...] = Field(description="plugins judged by folder content")
    skipped: tuple[str, ...] = Field(
        description="plugins left to their integrity script"
    )
