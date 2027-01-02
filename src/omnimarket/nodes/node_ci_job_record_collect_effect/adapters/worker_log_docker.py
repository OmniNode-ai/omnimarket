# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The worker logs of the runner containers on this host, read through docker.

A log is named ``<container>/<file>``. A recreated container loses its logs, which is why the tick is frequent.
"""

from __future__ import annotations

import re
import subprocess

# Relative to the runner image's working directory, the actions-runner install.
_DIAG = "_diag"


def _docker(*args: str, timeout_s: float) -> str:
    try:
        done = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"docker {args[0]} timed out") from exc
    if done.returncode != 0:
        raise OSError(f"docker {args[0]} exited {done.returncode}")
    return done.stdout


class DockerWorkerLogs:
    def containers(self, *, timeout_s: float) -> list[str]:
        return _docker("ps", "--format", "{{.Names}}", timeout_s=timeout_s).split()

    def files(self, container: str, *, timeout_s: float) -> list[str]:
        listing = _docker("exec", container, "ls", _DIAG, timeout_s=timeout_s)
        return [f for f in listing.split() if re.fullmatch(r"Worker_.*\.log", f)]

    def read(self, name: str, *, timeout_s: float) -> str:
        container, file = name.split("/", 1)
        return _docker("exec", container, "cat", f"{_DIAG}/{file}", timeout_s=timeout_s)
