# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDockerEngine: the only place onex stack calls the Docker engine itself (OMN-26620 amendment 26, AC171).

Compose calls stay with omnibase_infra's run_compose. These are the engine calls around them: whether Docker
answers, whether compose is there, and starting or quitting Docker Desktop on macOS, and the read of one container
that the retention of an ended run asks through ``python -m`` (``__main__``). The effect-bypass scanner
sanctions this package for docker administration (AC172), as it does the host installer and lab nodes.
"""

from __future__ import annotations

import re
import subprocess
import sys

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


_CONTAINER_ID = re.compile(r"[0-9a-fA-F]{12,64}")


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


def command_for(request: ModelDockerEngineRequest) -> tuple[str, ...]:
    """The argv of one request; build_image, push_image and run_container carry their operands on the request."""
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
    if request.operation is EnumDockerEngineOperation.INSPECT_CONTAINER:
        # Only an id: nothing that docker could read as an option or a second name.
        if not _CONTAINER_ID.fullmatch(request.reference or ""):
            raise ValueError("inspect_container needs a container id of 12 to 64 hex")
        return ("docker", "inspect", "--type", "container", str(request.reference))
    return _COMMANDS[request.operation]


class HandlerDockerEngine:
    """Make one Docker engine call and return what it said."""

    @classmethod
    def command_line(cls, argv: list[str]) -> int:
        """Answer ``inspect-container <id>`` with the result as one JSON line.

        Exit 0 means the handler answered; the result's own ``code`` says how the
        call went. Any other words, or an id it refuses, start no process.
        """
        if len(argv) != 2 or argv[0] != "inspect-container":
            sys.stderr.write("usage: inspect-container <container id>\n")
            return 2
        request = ModelDockerEngineRequest(
            operation=EnumDockerEngineOperation.INSPECT_CONTAINER, reference=argv[1]
        )
        try:
            result = cls().handle(request)
        except ValueError as exc:
            sys.stderr.write(f"{exc}\n")
            return 2
        sys.stdout.write(result.model_dump_json() + "\n")
        return 0

    def handle(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        code, detail, output = _run(
            list(command_for(request)), timeout=request.timeout_s
        )
        return ModelDockerEngineResult(
            operation=request.operation, code=code, detail=detail, output=output
        )


__all__ = ["HandlerDockerEngine", "command_for"]
