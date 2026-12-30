# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerDockerEngine: the only place onex stack calls the Docker engine itself (OMN-26620 amendment 26, AC171).

Compose calls stay with omnibase_infra's run_compose. These are the engine calls around them: whether Docker
answers, whether compose is there, and starting or quitting Docker Desktop on macOS. The effect-bypass scanner
sanctions this package for docker administration (AC172), as it does the host installer and lab nodes.
"""

from __future__ import annotations

import contextlib
import logging
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from importlib import resources

import yaml

from omnimarket.models.docker_engine import (
    EnumDockerEngineOperation,
    ModelDockerEngineRequest,
    ModelDockerEngineResult,
)
from omnimarket.nodes.node_docker_engine_effect.models.model_container_limits import (
    ModelContainerLimits,
    ModelSigtermRemoval,
)

_log = logging.getLogger(__name__)


class _SigtermStop(BaseException):
    """Raised on the first SIGTERM while a run is held."""


@contextlib.contextmanager
def _sigterm_held() -> Iterator[Callable[[], None]]:
    """Let SIGTERM unwind to the container's removal, then end the process by it.

    Only the default disposition is taken over, on the main thread: a process
    that ignores or handles SIGTERM keeps its own. The yielded call makes a
    later SIGTERM wait for the removal instead of raising.
    """
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL
    ):
        yield lambda: None
        return
    received = False
    held = False

    def hold() -> None:
        nonlocal held
        held = True

    def handler(signum: int, frame: object) -> None:
        nonlocal received
        received = True
        if not held:
            hold()
            raise _SigtermStop

    try:
        signal.signal(signal.SIGTERM, handler)
        yield hold
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        if received:
            signal.raise_signal(signal.SIGTERM)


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


def _declared_sigterm_removal() -> ModelSigtermRemoval:
    """The node contract's sigterm_removal; a missing or unbounded value raises."""
    text = (
        resources.files("omnimarket.nodes.node_docker_engine_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return ModelSigtermRemoval.model_validate(
        yaml.safe_load(text).get("sigterm_removal")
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
        stop = _declared_sigterm_removal()
        with _sigterm_held() as hold:
            try:
                code, detail, output = _run(argv, timeout=request.timeout_s)
                hold()
            except BaseException as exc:
                hold()
                note = self._removal_note(
                    name, stop if isinstance(exc, _SigtermStop) else None
                )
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
    def _removal_note(
        name: str, stopped: ModelSigtermRemoval | None = None
    ) -> str | None:
        """Force-remove a failed run's container; report only a failed removal.

        A SIGTERM can arrive before docker has created the container, so then the
        removal is repeated until the container is there or the declared wait ends.
        """
        deadline = time.monotonic() + (stopped.wait_s if stopped else 0)
        while True:
            code, stderr, _ = _run(["docker", "rm", "--force", name])
            absent = "No such container" in stderr
            if not (stopped and absent) or time.monotonic() >= deadline:
                break
            time.sleep(stopped.poll_s)
        if code != 0 and not absent:
            note = f"container {name} was not removed: {stderr}"
        elif stopped and absent:
            note = f"container {name} did not appear in {stopped.wait_s} s"
        else:
            return None
        _log.warning("%s", note)
        return note


__all__ = ["HandlerDockerEngine", "command_for"]
