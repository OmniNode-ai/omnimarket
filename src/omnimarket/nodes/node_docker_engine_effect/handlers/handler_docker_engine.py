# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDockerEngine: the only place onex stack calls the Docker engine itself (OMN-26620 amendment 26, AC171).

Compose calls stay with omnibase_infra's run_compose. These are the engine calls around them: whether Docker
answers, whether compose is there, and starting or quitting Docker Desktop on macOS. The effect-bypass scanner
sanctions this package for docker administration (AC172), as it does the host installer and lab nodes.
"""

from __future__ import annotations

import subprocess

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)

_COMMANDS: dict[EnumDockerEngineOperation, tuple[str, ...]] = {
    EnumDockerEngineOperation.STATE: (
        "docker",
        "info",
        "--format",
        "{{.ServerVersion}}",
    ),
    EnumDockerEngineOperation.COMPOSE_VERSION: ("docker", "compose", "version"),
    EnumDockerEngineOperation.DESKTOP_CLI: ("docker", "desktop", "--help"),
    EnumDockerEngineOperation.START_DESKTOP: ("docker", "desktop", "start"),
    EnumDockerEngineOperation.OPEN_DESKTOP: ("open", "-a", "Docker"),
    EnumDockerEngineOperation.STOP_DESKTOP: ("docker", "desktop", "stop"),
    EnumDockerEngineOperation.QUIT_DESKTOP_APP: (
        "osascript",
        "-e",
        'quit app "Docker"',
    ),
    # Each running container and its compose project, one per line (AC160).
    EnumDockerEngineOperation.RUNNING_CONTAINERS: (
        "docker",
        "ps",
        "--format",
        '{{.Names}}\t{{.Label "com.docker.compose.project"}}',
    ),
}


def _run(cmd: list[str], timeout: int = 30) -> tuple[int, str, str]:
    """Exit code, stderr, stdout. A missing program is exit 127 and a command
    that hangs is exit 124, never raised."""
    try:
        done = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False
        )
    except FileNotFoundError:
        return 127, "", ""
    except subprocess.TimeoutExpired:
        return 124, f"{cmd[0]} did not answer in {timeout} s", ""
    return done.returncode, done.stderr.strip(), done.stdout.strip()


# The calls on one named container or volume; the name follows these words.
_TARGET_COMMANDS: dict[EnumDockerEngineOperation, tuple[str, ...]] = {
    EnumDockerEngineOperation.BUILDER_CACHE_SIZE: ("docker", "exec"),
    EnumDockerEngineOperation.REMOVE_CONTAINER: ("docker", "rm", "-f"),
    EnumDockerEngineOperation.REMOVE_VOLUME: ("docker", "volume", "rm"),
}
# Creation time, open exec sessions (every buildx client is one) and the volume mounted at the state directory.
_BUILDER_FACTS_FORMAT = (
    "{{.Created}}\t{{json .ExecIDs}}\t"
    '{{range .Mounts}}{{if eq .Destination "%s"}}{{.Name}}{{end}}{{end}}'
)


def _target(request: ModelDockerEngineRequest) -> str:
    """The container or volume named, never one docker would read as an option."""
    if not request.reference or request.reference.startswith("-"):
        raise ValueError(f"{request.operation} needs a reference that is not an option")
    return request.reference


def command_for(request: ModelDockerEngineRequest) -> tuple[str, ...]:
    """The argv of one request; the calls that act on something carry their operands on the request."""
    if request.operation is EnumDockerEngineOperation.BUILDER_FACTS:
        if not request.state_dir:
            raise ValueError("builder_facts needs state_dir")
        facts = _BUILDER_FACTS_FORMAT % request.state_dir
        return ("docker", "inspect", "--format", facts, _target(request))
    if request.operation in _TARGET_COMMANDS:
        argv = (*_TARGET_COMMANDS[request.operation], _target(request))
        if request.operation is EnumDockerEngineOperation.BUILDER_CACHE_SIZE:
            # BuildKit's own record of its cache.
            return (*argv, "buildctl", "du")
        return argv
    if request.operation is EnumDockerEngineOperation.BUILD_IMAGE:
        if not (request.reference and request.dockerfile and request.context):
            raise ValueError("build_image needs reference, dockerfile and context")
        args = [part for arg in request.build_args for part in ("--build-arg", arg)]
        return (
            "docker",
            "build",
            "--file",
            request.dockerfile,
            *args,
            "--tag",
            request.reference,
            request.context,
        )
    if request.operation is EnumDockerEngineOperation.PUSH_IMAGE:
        if not request.reference:
            raise ValueError("push_image needs reference")
        return ("docker", "push", request.reference)
    if request.operation is EnumDockerEngineOperation.RUN_CONTAINER:
        if not (request.reference and request.command):
            raise ValueError("run_container needs reference and command")
        volumes = [part for mount in request.volumes for part in ("--volume", mount)]
        env = [part for value in request.env for part in ("--env", value)]
        return (
            "docker",
            "run",
            "--rm",
            *volumes,
            *env,
            request.reference,
            *request.command,
        )
    return _COMMANDS[request.operation]


class HandlerDockerEngine:
    """Make one Docker engine call and return what it said."""

    def handle(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        argv = command_for(request)
        code, detail, output = _run(list(argv), timeout=request.timeout_s)
        return ModelDockerEngineResult(
            operation=request.operation,
            argv=argv,
            code=code,
            detail=detail,
            output=output,
        )


__all__ = ["HandlerDockerEngine", "command_for"]
