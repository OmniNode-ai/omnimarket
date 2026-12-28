# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The docker command a lab lane is about to run, and the verdict on it."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLaneContainerRunRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: tuple[str, ...]
    """The arguments after ``docker``."""
    shared_store: str = ""
    """The host's shared package store folder, empty when the host names none."""
    container_mounts: tuple[str, ...] = ()
    """For exec: the mount destinations of the running container."""
    container_workdir: str = ""
    """For exec: the running container's working directory."""


class ModelLaneContainerRunVerdict(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: tuple[str, ...]
    """The arguments to give the real docker; unchanged when refused."""
    refusal: str = ""
    """Empty when the command may run, else the refusal, which starts with its name."""
