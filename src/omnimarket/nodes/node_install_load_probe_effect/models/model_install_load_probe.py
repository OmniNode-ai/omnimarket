# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the install load check."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EnumInstallLoadVerdict(StrEnum):
    """What one reading says about an installed tree. Only ``LOADED`` is a pass."""

    LOADED = "loaded"
    NOT_LOADED = "not_loaded"
    UNREADABLE = "unreadable"


class ModelInstallLoadProbeRequest(BaseModel):
    """One installed plugin tree to load on this host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    plugin: str = Field(pattern=r"^[^@\s]+@[^@\s]+$", description="name@marketplace")
    install_path: str = Field(min_length=1, description="The tree just installed")
    installed_plugins: str = Field(
        default="",
        description=(
            "This host's installed_plugins.json; empty for a tree no record names, "
            "such as an isolated branch install"
        ),
    )
    engine: str = Field(
        min_length=1, description="The engine executable on this host, by name or path"
    )
    timeout_s: float = Field(
        gt=0,
        description="How long to wait for the startup line; the caller declares it",
    )


class ModelInstallLoadProbeResult(BaseModel):
    """The verdict and the facts it was read from."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumInstallLoadVerdict
    # The word the local runtime reads: a run whose result says failed exits non-zero,
    # so a caller that reads only the exit code cannot pass a tree that did not load.
    status: Literal["passed", "failed"]
    reason: str
    plugin: str
    install_path: str
    installed_version: str = ""
    loaded_version: str = ""
    engine_version: str = ""
    listed_commands: int = 0
    load_errors: tuple[str, ...] = ()
