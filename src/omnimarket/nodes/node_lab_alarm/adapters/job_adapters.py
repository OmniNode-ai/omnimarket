# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Job readers for node_lab_alarm's failed-jobs condition (OMN-28033): kubectl through the overlay's argv prefix, and an in-memory double."""

from __future__ import annotations

import json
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
        cronjobs: Mapping[str, str] | None = None,
        deployments: Mapping[str, str] | None = None,
        namespaces: Sequence[str] | None = None,
        workloads: Mapping[str, str] | None = None,
    ) -> None:
        #: Namespace to its Deployment list document.
        self.deployments = dict(deployments or {})
        self.documents = dict(documents or {})
        #: ``<namespace>/<name>`` to its document; a CronJob not named here does not exist.
        self.cronjobs = dict(cronjobs or {})
        self.unreadable = dict(unreadable or {})
        #: The cluster's namespace names; None when the list cannot be read.
        self.namespaces = None if namespaces is None else tuple(namespaces)
        #: Namespace to its workload list document.
        self.workloads = dict(workloads or {})
        self.calls: list[str] = []

    def read(self, namespace: str, timeout: float) -> str:
        self.calls.append(namespace)
        if namespace in self.unreadable:
            raise JobsUnreadableError(self.unreadable[namespace])
        if namespace not in self.documents:
            raise JobsUnreadableError(f"{namespace} is not a fixture namespace")
        return self.documents[namespace]

    def read_deployments(self, namespace: str, timeout: float) -> str:
        if namespace in self.unreadable:
            raise JobsUnreadableError(self.unreadable[namespace])
        if namespace not in self.deployments:
            raise JobsUnreadableError(f"{namespace} is not a fixture namespace")
        return self.deployments[namespace]

    def read_cronjob(self, namespace: str, cronjob: str, timeout: float) -> str:
        if namespace in self.unreadable:
            raise JobsUnreadableError(self.unreadable[namespace])
        return self.cronjobs.get(f"{namespace}/{cronjob}", "")

    def read_namespaces(self, timeout: float) -> str:
        if self.namespaces is None:
            raise JobsUnreadableError("the fixture lists no namespaces")
        return json.dumps(
            {"items": [{"metadata": {"name": name}} for name in self.namespaces]}
        )

    def read_workloads(self, namespace: str, timeout: float) -> str:
        if namespace in self.unreadable:
            raise JobsUnreadableError(self.unreadable[namespace])
        if namespace not in self.workloads:
            raise JobsUnreadableError(f"{namespace} has no fixture workload list")
        return self.workloads[namespace]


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
        args = ["get", "jobs", "-n", namespace, "-o", "json"]
        document = self._run(args, f"kubectl get jobs -n {namespace}", timeout)
        if not document.strip():
            raise JobsUnreadableError(
                f"kubectl get jobs -n {namespace} printed nothing"
            )
        return document

    def read_deployments(self, namespace: str, timeout: float) -> str:
        args = ["get", "deployments", "-n", namespace, "-o", "json"]
        return self._run(args, f"kubectl get deployments -n {namespace}", timeout)

    def read_cronjob(self, namespace: str, cronjob: str, timeout: float) -> str:
        args = ["get", "cronjob", cronjob, "-n", namespace, "-o", "json"]
        return self._run(
            [*args, "--ignore-not-found"],
            f"kubectl get cronjob {cronjob} -n {namespace}",
            timeout,
        ).strip()

    def read_namespaces(self, timeout: float) -> str:
        args = ["get", "namespaces", "-o", "json"]
        return self._run(args, "kubectl get namespaces", timeout)

    def read_workloads(self, namespace: str, timeout: float) -> str:
        kinds = "deployments,statefulsets,daemonsets"
        args = ["get", kinds, "-n", namespace, "-o", "json"]
        return self._run(args, f"kubectl get workloads -n {namespace}", timeout)

    def _run(self, args: Sequence[str], label: str, timeout: float) -> str:
        try:
            result = subprocess.run(
                self._argv(args),
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise JobsUnreadableError(f"{label} failed: {type(exc).__name__}") from None
        if result.returncode != 0:
            raise JobsUnreadableError(
                f"{label} exited {result.returncode}: "
                f"{(result.stderr or '').strip()[:200]}"
            )
        return result.stdout or ""
