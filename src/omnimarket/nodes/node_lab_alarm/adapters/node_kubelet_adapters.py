# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readers for node_lab_alarm's node-unreachable condition (OMN-27589): the node list and each kubelet's health path."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_node_unreachable import (
    ModelKubeletRead,
)
from omnimarket.nodes.node_lab_alarm.protocols import NodeKubeletUnreadableError

__all__ = ["InMemoryNodeKubeletReader", "KubectlNodeKubeletReader"]


class InMemoryNodeKubeletReader:
    """The reader of an in-memory bus: there is no cluster behind it, so every read refuses."""

    def read_nodes(self, kubectl_command: Sequence[str], timeout: float) -> str:
        raise NodeKubeletUnreadableError("no cluster behind an in-memory bus")

    def read_kubelet_health(
        self, kubectl_command: Sequence[str], node: str, timeout: float
    ) -> ModelKubeletRead:
        raise NodeKubeletUnreadableError("no cluster behind an in-memory bus")


class KubectlNodeKubeletReader:
    """``kubectl get nodes`` and ``kubectl get --raw`` through the overlay's argv prefix, read only.

    Behind ssh the arguments are shell-quoted, because ssh hands the joined text to a remote shell; any other prefix
    takes them as they are. A kubectl that does not start or does not answer in time raises
    ``NodeKubeletUnreadableError``: the hang is not an answer from the API server about the node.
    """

    def _run(
        self, kubectl_command: Sequence[str], args: Sequence[str], timeout: float
    ) -> subprocess.CompletedProcess[str]:
        if Path(kubectl_command[0]).name == "ssh":
            args = [shlex.quote(part) for part in args]
        try:
            return subprocess.run(
                [*kubectl_command, *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise NodeKubeletUnreadableError(
                f"kubectl failed: {type(exc).__name__}"
            ) from None

    def read_nodes(self, kubectl_command: Sequence[str], timeout: float) -> str:
        result = self._run(kubectl_command, ["get", "nodes", "-o", "json"], timeout)
        if result.returncode != 0:
            raise NodeKubeletUnreadableError(
                f"kubectl get nodes exited {result.returncode}: "
                f"{(result.stderr or '').strip()[:200]}"
            )
        return result.stdout or ""

    def read_kubelet_health(
        self, kubectl_command: Sequence[str], node: str, timeout: float
    ) -> ModelKubeletRead:
        result = self._run(
            kubectl_command,
            ["get", "--raw", f"/api/v1/nodes/{node}/proxy/healthz"],
            timeout,
        )
        return ModelKubeletRead(
            returncode=result.returncode,
            stdout=result.stdout or "",
            stderr=result.stderr or "",
        )
