# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDockerEngine: the only place onex stack calls the Docker engine itself (OMN-26620 amendment 26, AC171).

Compose calls stay with omnibase_infra's run_compose. These are the engine calls around them: whether Docker
answers, whether compose is there, and starting or quitting Docker Desktop on macOS. The effect-bypass scanner
sanctions this package for docker administration (AC172), as it does the host installer and lab nodes.
"""

from __future__ import annotations

import subprocess
import uuid
from importlib import resources

import yaml

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_docker_engine_effect.models.model_container_limits import (
    ModelContainerLimits,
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


def _declared_limits() -> ModelContainerLimits:
    """The node contract's run_container_limits; a missing or unlimited value raises."""
    text = (
        resources.files("omnimarket.nodes.node_docker_engine_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return ModelContainerLimits.model_validate(
        yaml.safe_load(text).get("run_container_limits")
    )


def command_for(request: ModelDockerEngineRequest) -> tuple[str, ...]:
    """The argv of one request; build_image, push_image and run_container carry their operands on the request.

    run_container also carries the limits the node contract declares, so no caller can start an unbounded container.
    """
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
        if request.reference.startswith("-"):
            raise ValueError(
                "run_container needs an image reference, not a docker option"
            )
        limits = _declared_limits()
        volumes = [part for mount in request.volumes for part in ("--volume", mount)]
        env = [part for value in request.env for part in ("--env", value)]
        return (
            "docker",
            "run",
            "--rm",
            "--name",
            f"onex-run-{uuid.uuid4().hex}",
            "--memory",
            limits.memory,
            "--memory-swap",
            limits.memory_swap,
            "--pids-limit",
            str(limits.pids_limit),
            *volumes,
            *env,
            request.reference,
            *request.command,
        )
    return _COMMANDS[request.operation]


class HandlerDockerEngine:
    """Make one Docker engine call and return what it said."""

    def handle(self, request: ModelDockerEngineRequest) -> ModelDockerEngineResult:
        argv = list(command_for(request))
        if request.operation is not EnumDockerEngineOperation.RUN_CONTAINER:
            code, detail, output = _run(argv, timeout=request.timeout_s)
            return ModelDockerEngineResult(
                operation=request.operation, code=code, detail=detail, output=output
            )
        name = argv[argv.index("--name") + 1]
        try:
            code, detail, output = _run(argv, timeout=request.timeout_s)
        except BaseException as exc:
            note = self._removal_note(name)
            if note is not None:
                exc.add_note(note)
            raise
        if code != 0:
            note = self._removal_note(name)
            if note is not None:
                detail = f"{detail}; {note}" if detail else note
        return ModelDockerEngineResult(
            operation=request.operation, code=code, detail=detail, output=output
        )

    @staticmethod
    def _removal_note(name: str) -> str | None:
        """Force-remove a failed run's container; report only a failed removal."""
        code, stderr, _ = _run(["docker", "rm", "--force", name])
        if code != 0 and "No such container" not in stderr:
            return f"container {name} was not removed: {stderr}"
        return None


__all__ = ["HandlerDockerEngine", "command_for"]
