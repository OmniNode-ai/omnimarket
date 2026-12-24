# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The worker logs of the runner containers on this host, read through docker.

A log is named ``<container>/<file>``. A recreated container loses its logs, which is why the tick is frequent.
"""

from __future__ import annotations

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
    def __init__(self, container_filter: str) -> None:
        self._filter = container_filter

    def names(self, *, timeout_s: float) -> list[str]:
        containers = _docker(
            "ps",
            "--filter",
            f"name={self._filter}",
            "--format",
            "{{.Names}}",
            timeout_s=timeout_s,
        ).split()
        names: list[str] = []
        for container in sorted(containers):
            try:
                listing = _docker("exec", container, "ls", _DIAG, timeout_s=timeout_s)
            except OSError:
                # One stopping container does not stop the pass; a failed `docker ps` does.
                continue
            names.extend(
                f"{container}/{file}"
                for file in listing.split()
                if file.startswith("Worker_") and file.endswith(".log")
            )
        return names

    def read(self, name: str, *, timeout_s: float) -> str:
        container, file = name.split("/", 1)
        return _docker("exec", container, "cat", f"{_DIAG}/{file}", timeout_s=timeout_s)
