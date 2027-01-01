# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request, result and overlay for the lab-work serve unit installer and its system volume step."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelServeUnitsRequest(BaseModel):
    """Install, inspect or remove the serve units of one Linux pool host, or grow its system volume.

    ``unit: system-volume`` (OMN-28167) grows the logical volume mounted at ``/`` to the host row's ``system_volume_gib``:
    ``dry-run`` and ``status`` read and print both sizes, ``install`` grows, ``uninstall`` is refused. It needs no
    ``serve_root``, ``registry_root`` or ``home``; the serve units need all three.

    ``unit: serve-drop-ins`` retires lane-worktree drop-ins of the declared units and restarts idle ones, writing no unit,
    environment file or work root, so the work root volume bar does not apply to it. It needs only ``home``.

    ``host_name`` is a row of the lab_hosts overlay. ``serve_root`` is the registry root whose omnimarket venv runs the
    serve (``OMNIBASE_PATH`` in the unit's environment) and ``registry_root`` the registry root the lanes and the clone
    sync work under; ``platform`` is ``launchd`` for a macOS host (property lists in the home's LaunchAgents, the serve
    and its lane serves only) and ``systemd`` for a Linux one; on a host served from its registry root they are the same path. ``skill_overlay_roots`` replaces the
    roots this node's overlay declares for the host; neither supplying any is a refusal, never a default.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: Literal["lab-work-serve-systemd", "system-volume", "serve-drop-ins"] = (
        "lab-work-serve-systemd"
    )
    mode: Literal["dry-run", "install", "status", "uninstall"] = "dry-run"
    platform: Literal["systemd", "launchd"] = "systemd"
    host_name: str
    serve_root: str = ""
    registry_root: str = ""
    home: str = ""
    knowledge_base_path: str | None = None
    skill_overlay_roots: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _the_serve_units_name_their_roots(self) -> ModelServeUnitsRequest:
        if self.unit == "lab-work-serve-systemd":
            missing = [
                name
                for name in ("serve_root", "registry_root", "home")
                if not getattr(self, name)
            ]
            if missing:
                raise ValueError(f"unit {self.unit} needs {', '.join(missing)}")
        if self.unit == "serve-drop-ins" and not self.home:
            raise ValueError(f"unit {self.unit} needs home")
        return self


class ModelSystemVolumeReading(BaseModel):
    """The system volume as last read: before a grow on a dry run or a refusal, after it on an install (OMN-28167)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    volume: str = Field(min_length=1)
    volume_group: str = Field(min_length=1)
    filesystem: str = Field(min_length=1)
    current_bytes: int = Field(ge=0)
    wanted_bytes: int = Field(ge=0)
    volume_group_free_bytes: int = Field(ge=0)
    filesystem_bytes: int = Field(ge=0)


class ModelServeUnitsResult(BaseModel):
    """``status`` is ``success``, ``failure`` or ``refused``; a refusal carries a typed ``reason``.

    ``changed`` says whether the request wrote, removed or started anything (a dry-run: would). ``environments`` holds
    the rendered environment file text by file name, so a dry-run and an install print the same bytes.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    mode: str
    status: str
    exit_code: int = 0
    reason: str = ""
    stdout: str = ""
    stderr: str = ""
    changed: bool = False
    environments: dict[str, str] = Field(default_factory=dict)
    # The registry root's omni_worktrees: undeclared, would-link, linked, already-linked or held: <n> entries ... (OMN-26371).
    worktree_root: str = ""
    # The system-volume step's reading; absent for the serve units.
    system_volume: ModelSystemVolumeReading | None = None


class ModelUnitDeclaration(BaseModel):
    """One systemd user unit: its name, ticket, environment file, log directory (both relative to the home) and probe."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    ticket: str = Field(min_length=1)
    env_file: str = Field(min_length=1)
    log_directory: str = Field(min_length=1)
    import_probe: str = Field(min_length=1)


class ModelDeclaredClone(BaseModel):
    """A repository of the host's declared clones and a path inside it (empty: the clone itself)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(min_length=1)
    inside: str = ""


class ModelLaneServeUnit(ModelUnitDeclaration):
    """An extra serve unit on the same lab-work serve, on another bus lane with its own work directory."""

    bus_lane: str = Field(min_length=1)
    work_directory: str = Field(min_length=1)


class ModelServeUnitsOverlay(BaseModel):
    """This node's overlay: the private names of the units and clones, and the overlay roots of each host's serve.

    A root of ``skill_overlay_roots`` begins with the registry-root variable and is expanded against the host's registry
    root. ``lane_environment`` maps a variable a lane runs with to the clone it derives from.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    serve: ModelUnitDeclaration
    clone_refresh: ModelUnitDeclaration
    lane_serves: tuple[ModelLaneServeUnit, ...] = ()
    lane_environment: dict[str, ModelDeclaredClone]
    knowledge_base: ModelDeclaredClone
    knowledge_base_variable: str = Field(min_length=1)
    skill_overlay_roots: dict[str, tuple[str, ...]]

    @model_validator(mode="after")
    def _no_repeated_unit_names(self) -> ModelServeUnitsOverlay:
        units = [self.serve, self.clone_refresh, *self.lane_serves]
        names = [u.name for u in units]
        if len(names) != len(set(names)):
            raise ValueError("a unit name is declared more than once")
        envs = [Path(u.env_file).name for u in units]
        if len(envs) != len(set(envs)):
            raise ValueError("an environment file base name is declared more than once")
        logs = [u.log_directory for u in units]
        if len(logs) != len(set(logs)):
            raise ValueError("a log directory is declared more than once")
        return self
