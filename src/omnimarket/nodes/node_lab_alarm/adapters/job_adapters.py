# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Job readers for node_lab_alarm's failed-jobs condition (OMN-28033): kubectl through the overlay's argv prefix, and an in-memory double."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Mapping, Sequence

from omnimarket.nodes.node_lab_alarm.protocols import JobsUnreadableError

__all__ = ["InMemoryJobReader", "SshKubectlJobReader"]


class InMemoryJobReader:
    """Serves the fixture documents by namespace; a namespace in ``unreadable`` refuses with its reason."""

    def __init__(
        self,
        documents: Mapping[str, str] | None = None,
        unreadable: Mapping[str, str] | None = None,
    ) -> None:
        self.documents = dict(documents or {})
        self.unreadable = dict(unreadable or {})
        self.calls: list[str] = []

    def read(self, namespace: str, timeout: float) -> str:
        self.calls.append(namespace)
        if namespace in self.unreadable:
            raise JobsUnreadableError(self.unreadable[namespace])
        if namespace not in self.documents:
            raise JobsUnreadableError(f"{namespace} is not a fixture namespace")
        return self.documents[namespace]


class SshKubectlJobReader:
    """``kubectl get jobs -n <namespace> -o json`` through the overlay's argv prefix, read only.

    The prefix reaches kubectl where the lab cluster is (ssh to the lab server host, with its own sudo): the alarm
    host cannot see the cluster. Behind anything but a bare ``kubectl`` the arguments are shell-quoted, because ssh
    hands the joined text to a remote shell. A namespace the cluster refuses, a kubectl that does not answer in time
    or an empty answer raises ``JobsUnreadableError``; nothing here returns a document it did not read.
    """

    def __init__(self, kubectl_command: Sequence[str]) -> None:
        self._prefix = list(kubectl_command)

    def _argv(self, args: Sequence[str]) -> list[str]:
        if self._prefix == ["kubectl"]:
            return [*self._prefix, *args]
        return [*self._prefix, *(shlex.quote(part) for part in args)]

    def read(self, namespace: str, timeout: float) -> str:
        argv = self._argv(["get", "jobs", "-n", namespace, "-o", "json"])
        try:
            result = subprocess.run(
                argv, capture_output=True, text=True, check=False, timeout=timeout
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise JobsUnreadableError(
                f"kubectl get jobs -n {namespace} failed: {type(exc).__name__}"
            ) from None
        if result.returncode != 0:
            raise JobsUnreadableError(
                f"kubectl get jobs -n {namespace} exited {result.returncode}: "
                f"{(result.stderr or '').strip()[:200]}"
            )
        if not (result.stdout or "").strip():
            raise JobsUnreadableError(
                f"kubectl get jobs -n {namespace} printed nothing"
            )
        return result.stdout
