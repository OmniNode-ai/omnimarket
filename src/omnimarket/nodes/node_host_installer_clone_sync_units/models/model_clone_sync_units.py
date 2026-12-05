# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result for the canonical clone sync unit installer."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelCloneSyncUnitsRequest(BaseModel):
    """Install, inspect or remove the canonical clone sync agent of one host.

    ``unit`` names a declaration in this node's contract: ``canonical-clone-sync`` (launchd) or
    ``canonical-clone-sync-systemd`` (a systemd user timer). ``registry_root`` is the registry root the tick runs from and
    ``workspace_config_root`` supplies the bus lane declarations used by the claims reader;
    neither root has a default. ``project_path`` selects a durable branch checkout, pinned by
    ``expected_revision``, instead of the registry's dispatch environment.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: Literal["canonical-clone-sync", "canonical-clone-sync-systemd"]
    mode: Literal["dry-run", "install", "status", "uninstall", "run-now"] = "dry-run"
    home: str
    registry_root: str
    workspace_config_root: str = Field(min_length=1)
    overlay_roots: str = ""
    project_path: str = ""
    expected_revision: str = Field(default="", pattern=r"^(?:[0-9a-f]{40})?$")
    onex_state_dir: str | None = None


class ModelCloneSyncUnitsResult(BaseModel):
    """``status`` is ``success``, ``failure`` or ``refused``; ``rendered`` holds the unit text by file name."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    mode: str
    status: str
    exit_code: int = 0
    reason: str = ""
    stdout: str = ""
    stderr: str = ""
    changed: bool = False
    rendered: dict[str, str] = Field(default_factory=dict)
    project: str = ""
    revision: str = ""
