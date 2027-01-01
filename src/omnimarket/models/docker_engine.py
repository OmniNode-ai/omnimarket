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
    RUN_CONTAINER = "run_container"
    BUILDER_FACTS = "builder_facts"
    BUILDER_CACHE_SIZE = "builder_cache_size"
    REMOVE_CONTAINER = "remove_container"
    REMOVE_VOLUME = "remove_volume"


class ModelDockerEngineRequest(BaseModel):
    """Which engine call to make, and how long it may take."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumDockerEngineOperation
    timeout_s: int = Field(default=30, ge=1, le=3600)
    reference: str | None = Field(
        default=None,
        description=(
            "The image reference to tag (build_image), push (push_image) or run (run_container); the container "
            "(builder_facts, builder_cache_size, remove_container) or volume (remove_volume) acted on."
        ),
    )
    state_dir: str | None = Field(
        default=None,
        description="builder_facts: where the builder's state volume is mounted.",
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
    volumes: tuple[str, ...] = Field(
        default=(), description="run_container: each host:container[:ro] mount."
    )
    env: tuple[str, ...] = Field(
        default=(), description="run_container: each NAME=value variable."
    )
    command: tuple[str, ...] = Field(
        default=(), description="run_container: the argv run inside the container."
    )


class ModelDockerEngineResult(BaseModel):
    """The call's exit code and its own text, which onex logs and never shows."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: EnumDockerEngineOperation
    argv: tuple[str, ...] = Field(default=(), description="The command that ran.")
    code: int = Field(
        description="Exit code; 127 when the program is missing, 124 when it hung."
    )
    detail: str = Field(
        default="", description="The program's stderr, for the log only."
    )
    output: str = Field(default="", description="The program's stdout.")
