# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Restart-count adapters for node_lab_alarm's container-restarts condition (OMN-23934): docker inspect, kubectl get pods, the lane manifest bounds, and in-memory doubles."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_container_restarts import (
    ModelPodContainerRead,
)
from omnimarket.nodes.node_lab_alarm.protocols import (
    ContainerUnreadableError,
    PodsUnreadableError,
    RestartBoundsUnreadableError,
)

_MEMORY_KILL = "OOMKilled"

__all__ = [
    "InMemoryPodRestartReader",
    "InMemoryRestartBounds",
    "InMemoryRestartReader",
    "KubectlPodRestartReader",
    "SshDockerRestartReader",
    "YamlLaneManifestBounds",
]


class InMemoryRestartBounds:
    """Serves the declared restart bounds by container; a non-empty ``unreadable`` makes the read refuse with it."""

    def __init__(
        self, bounds: Mapping[str, int] | None = None, unreadable: str = ""
    ) -> None:
        self.declared = dict(bounds or {})
        self.unreadable = unreadable

    def bounds(self) -> dict[str, int]:
        if self.unreadable:
            raise RestartBoundsUnreadableError(self.unreadable)
        return dict(self.declared)


class InMemoryRestartReader:
    """Reads the fixture ``readings`` (restart count and status) by container; a listed ``unreadable`` container refuses."""

    def __init__(self) -> None:
        self.readings: dict[str, tuple[int, str]] = {}
        self.unreadable: dict[str, str] = {}
        self.crash_lines: dict[str, str] = {}
        self.calls: list[str] = []

    def crash_line(self, container: str, timeout: float) -> str:
        return self.crash_lines.get(container, "")

    def read(self, container: str, timeout: float) -> tuple[int, str]:
        self.calls.append(container)
        if container in self.unreadable:
            raise ContainerUnreadableError(self.unreadable[container])
        if container not in self.readings:
            raise ContainerUnreadableError(f"{container} is not a fixture container")
        return self.readings[container]


class InMemoryPodRestartReader:
    """Fixture pod reads by namespace; a listed ``unreadable`` namespace refuses, as does an unknown one."""

    def __init__(self) -> None:
        self.pods: dict[str, tuple[ModelPodContainerRead, ...]] = {}
        self.unreadable: dict[str, str] = {}

    def read(self, namespace: str, timeout: float) -> tuple[ModelPodContainerRead, ...]:
        if namespace in self.unreadable:
            raise PodsUnreadableError(self.unreadable[namespace])
        if namespace not in self.pods:
            raise PodsUnreadableError(f"{namespace} is not a fixture namespace")
        return self.pods[namespace]


def _termination_reason(status: Mapping[str, Any]) -> str:
    """The current or else the last termination reason; a memory kill in either wins."""
    reasons = [
        str(terminated["reason"])
        for key in ("state", "lastState")
        if (terminated := (status.get(key) or {}).get("terminated"))
        and terminated.get("reason")
    ]
    if _MEMORY_KILL in reasons:
        return _MEMORY_KILL
    return reasons[0] if reasons else ""


def _pod_containers(document: Any) -> tuple[ModelPodContainerRead, ...]:
    """Every container and init container of a pod list; a wrong shape raises."""
    reads: list[ModelPodContainerRead] = []
    for item in document["items"]:
        for key in ("containerStatuses", "initContainerStatuses"):
            for status in item["status"].get(key, []):
                reads.append(
                    ModelPodContainerRead(
                        pod=item["metadata"]["name"],
                        container=status["name"],
                        restarts=status["restartCount"],
                        termination_reason=_termination_reason(status),
                    )
                )
    return tuple(reads)


class KubectlPodRestartReader:
    """``kubectl get pods -n <ns> -o json`` through the overlay's argv prefix, read only.

    Behind ssh the arguments are shell-quoted, because ssh hands the joined text to a remote shell.
    """

    def __init__(self, kubectl_command: Sequence[str]) -> None:
        self._command = list(kubectl_command)

    def read(self, namespace: str, timeout: float) -> tuple[ModelPodContainerRead, ...]:
        args = ["get", "pods", "-n", namespace, "-o", "json"]
        if self._command and Path(self._command[0]).name == "ssh":
            args = [shlex.quote(part) for part in args]
        try:
            result = subprocess.run(
                [*self._command, *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise PodsUnreadableError(
                f"kubectl get pods -n {namespace} failed: {type(exc).__name__}"
            ) from None
        if result.returncode != 0:
            raise PodsUnreadableError(
                f"kubectl get pods -n {namespace} exited {result.returncode}: "
                f"{(result.stderr or '').strip()[:200]}"
            )
        try:
            reads = _pod_containers(json.loads(result.stdout or ""))
        except (ValueError, KeyError, TypeError, AttributeError):
            # The answer is never echoed: a pod document carries the containers' environment.
            raise PodsUnreadableError(
                f"kubectl get pods -n {namespace} printed an answer that is not a pod list"
            ) from None
        if not reads:
            # A namespace that does not exist answers an empty list too, so nothing read is not healthy.
            raise PodsUnreadableError(
                f"kubectl get pods -n {namespace} read no container"
            )
        return reads


_INSPECT_FORMAT = "{{.RestartCount}} {{.State.Status}}"
_LOG_TAIL_LINES = "400"
_CRASH_MARKER = re.compile(
    r"segmentation fault|sigsegv|sigabrt|assert(ion)? (failed|failure)|"
    r"\bfatal\b|\baborting\b|terminate called|core dumped|out of memory|\boom\b",
    re.IGNORECASE,
)
_CRASH_LINE_LIMIT = 200


class SshDockerRestartReader:
    """``docker inspect`` of one container, through the overlay's argv prefix: the restart count and the status.

    The prefix reaches docker where the lane runs (ssh to the lab host: the alarm host's own docker daemon cannot
    see the lane's containers). Behind anything but a bare ``docker`` the arguments are shell-quoted, because ssh
    hands the joined text to a remote shell. The command is a fixed argv run without a shell, read only. A
    container that is absent, a docker that does not answer, or an answer that is not ``<count> <status>`` raises
    ``ContainerUnreadableError``; nothing here returns a count it did not read.
    """

    def __init__(self, docker_command: Sequence[str]) -> None:
        self._prefix = list(docker_command)

    def _argv(self, args: Sequence[str]) -> list[str]:
        if self._prefix == ["docker"]:
            return [*self._prefix, *args]
        return [*self._prefix, *(shlex.quote(part) for part in args)]

    def crash_line(self, container: str, timeout: float) -> str:
        """The last log line of the container that names a crash, or an empty string; never raises.

        A crash line is evidence for the alarm, not a reading: a docker that cannot answer, or a log with no
        crash marker, yields an empty string and the alarm names it as not found.
        """
        argv = self._argv(["logs", "--tail", _LOG_TAIL_LINES, container])
        try:
            result = subprocess.run(
                argv, capture_output=True, text=True, check=False, timeout=timeout
            )
        except (subprocess.TimeoutExpired, OSError):
            return ""
        if result.returncode != 0:
            return ""
        lines = ((result.stdout or "") + "\n" + (result.stderr or "")).splitlines()
        for line in reversed(lines):
            if _CRASH_MARKER.search(line):
                return line.strip()[:_CRASH_LINE_LIMIT]
        return ""

    def read(self, container: str, timeout: float) -> tuple[int, str]:
        inspect = ["inspect", "-f", _INSPECT_FORMAT, container]
        argv = self._argv(inspect)
        try:
            result = subprocess.run(
                argv, capture_output=True, text=True, check=False, timeout=timeout
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise ContainerUnreadableError(
                f"docker inspect {container} failed: {type(exc).__name__}"
            ) from None
        if result.returncode != 0:
            raise ContainerUnreadableError(
                f"docker inspect {container} exited {result.returncode}: "
                f"{(result.stderr or '').strip()[:200]}"
            )
        fields = (result.stdout or "").split()
        if len(fields) < 2:
            raise ContainerUnreadableError(
                f"docker inspect {container} printed {result.stdout!r}"
            )
        try:
            return int(fields[0]), fields[1]
        except ValueError:
            raise ContainerUnreadableError(
                f"restart count for {container} is not an integer: {fields[0]!r}"
            ) from None


class YamlLaneManifestBounds:
    """The per-service ``restart_bound`` entries of one lane of the lane manifest, shared with the census detector.

    ``manifest_path`` may name ``${VARIABLE}`` references, resolved from ``environ``; one left unresolved refuses
    the read. Every declared bound of every lane is validated, as the census detector does, so a malformed bound
    anywhere is not read as a number. A lane that declares no bound refuses: nothing would be watched.
    """

    def __init__(
        self, manifest_path: str, lane: str, environ: Mapping[str, str]
    ) -> None:
        self._manifest_path = manifest_path
        self._lane = lane
        self._environ = dict(environ)

    def bounds(self) -> dict[str, int]:
        path = self._expanded_path()
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise RestartBoundsUnreadableError(
                f"lane manifest unreadable ({type(exc).__name__})"
            ) from None
        if not isinstance(data, dict) or not isinstance(data.get("lanes"), dict):
            raise RestartBoundsUnreadableError("lane manifest missing 'lanes'")
        lanes: dict[str, Any] = data["lanes"]
        for lane, spec in lanes.items():
            for service in (spec or {}).get("services", []):
                if "restart_bound" in service:
                    bound = service["restart_bound"]
                    if type(bound) is not int or bound < 0:
                        raise RestartBoundsUnreadableError(
                            f"{lane}/{service.get('name')}: restart_bound must be a "
                            "non-negative integer"
                        )
        if self._lane not in lanes:
            raise RestartBoundsUnreadableError(f"unknown census lane {self._lane!r}")
        declared = {
            service["name"]: service["restart_bound"]
            for service in (lanes[self._lane] or {}).get("services", [])
            if "restart_bound" in service
        }
        if not declared:
            raise RestartBoundsUnreadableError(
                f"census lane {self._lane!r} declares no restart_bound"
            )
        return declared

    def _expanded_path(self) -> str:
        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in self._environ:
                raise RestartBoundsUnreadableError(
                    f"lane manifest path names the unset variable {name}"
                )
            return self._environ[name]

        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", replace, self._manifest_path)
