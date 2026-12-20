# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of node_docker_engine_effect (OMN-26620 amendment 26).

Shared in omnimarket.models so the onex CLI can name them without reaching into the node."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class EnumDockerEngineOperation(StrEnum):
    """One Docker engine call each; the handler holds the command for each."""

    STATE = "state"
    COMPOSE_VERSION = "compose_version"
    DESKTOP_CLI = "desktop_cli"
    START_DESKTOP = "start_desktop"
    OPEN_DESKTOP = "open_desktop"
    STOP_DESKTOP = "stop_desktop"
    QUIT_DESKTOP_APP = "quit_desktop_app"
    RUNNING_CONTAINERS = "running_containers"
    BUILD_IMAGE = "build_image"
    PUSH_IMAGE = "push_image"


class ModelDockerEngineRequest(BaseModel):
    """Which engine call to make, and how long it may take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumDockerEngineOperation
    timeout_s: int = Field(default=30, ge=1, le=3600)
    reference: str | None = Field(
        default=None,
        description="The image reference to tag (build_image) or push (push_image).",
    )
    dockerfile: str | None = Field(
        default=None, description="build_image: the Dockerfile path."
    )
    context: str | None = Field(
        default=None, description="build_image: the build context directory."
    )
    build_args: tuple[str, ...] = Field(
        default=(), description="build_image: each NAME=value build argument."
    )


class ModelDockerEngineResult(BaseModel):
    """The call's exit code and its own text, which onex logs and never shows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumDockerEngineOperation
    code: int = Field(
        description="Exit code; 127 when the program is missing, 124 when it hung."
    )
    detail: str = Field(
        default="", description="The program's stderr, for the log only."
    )
    output: str = Field(default="", description="The program's stdout.")
