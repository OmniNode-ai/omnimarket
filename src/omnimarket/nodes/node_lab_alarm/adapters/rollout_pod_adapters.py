# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readers for node_lab_alarm's rollout-no-room condition (OMN-28116): the pods of every namespace."""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_lab_alarm.protocols import RolloutPodsUnreadableError

__all__ = ["InMemoryRolloutPodReader", "KubectlRolloutPodReader"]


class InMemoryRolloutPodReader:
    """The reader of an in-memory bus: there is no cluster behind it, so every read refuses."""

    def read_pods(self, kubectl_command: Sequence[str], timeout: float) -> str:
        raise RolloutPodsUnreadableError("no cluster behind an in-memory bus")


class KubectlRolloutPodReader:
    """``kubectl get pods --all-namespaces`` through the overlay's argv prefix, read only.

    Behind ssh the arguments are shell-quoted, because ssh hands the joined text to a remote shell.
    """

    def read_pods(self, kubectl_command: Sequence[str], timeout: float) -> str:
        args = ["get", "pods", "--all-namespaces", "-o", "json"]
        if Path(kubectl_command[0]).name == "ssh":
            args = [shlex.quote(part) for part in args]
        try:
            result = subprocess.run(
                [*kubectl_command, *args],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise RolloutPodsUnreadableError(
                f"kubectl failed: {type(exc).__name__}"
            ) from None
        if result.returncode != 0:
            # The command's own text is not carried: it can name the host behind the prefix.
            raise RolloutPodsUnreadableError(
                f"kubectl get pods exited {result.returncode}"
            )
        return result.stdout or ""
