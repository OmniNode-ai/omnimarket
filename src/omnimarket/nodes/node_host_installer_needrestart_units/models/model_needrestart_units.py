# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result for the needrestart unit installer."""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


class ModelNeedrestartUnitsRequest(BaseModel):
    """Install, inspect or remove one needrestart setting file of one host.

    ``unit`` names a declaration in this node's contract.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: Literal["k3s-agent-needrestart"]
    mode: Literal["dry-run", "install", "status", "uninstall"] = "dry-run"


class ModelNeedrestartUnitsResult(BaseModel):
    """``status`` is ``success`` or ``failure``; ``changed`` says whether this run altered the host."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit: str
    mode: str
    status: str
    exit_code: int = 0
    stdout: str = ""
    stderr: str = ""
    changed: bool = False


class ModelNeedrestartUnit(BaseModel):
    """One file the contract declares."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    mode: str
    content: str


class ModelNeedrestartUnitsWiring(BaseModel):
    """What the handler resolves from its container: the declared units and the host they are written to."""

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    units: dict[str, ModelNeedrestartUnit]
    runner: Runner
    root: Path
    sudo: tuple[str, ...]
