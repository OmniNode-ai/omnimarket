# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Size a uv cache on a limited number of CPUs, at idle I/O priority (OMN-28167).

``uv cache size`` sizes the threads of its walk from the CPUs it may run on and reads no variable for it, so the limit is on
the CPUs. Without ``taskset`` or ``ionice`` it cannot be applied, which is an error: a declared limit is never silently dropped.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    NotFinishedError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_uv_cache_size_walk import (
    ModelUvCacheSizeWalk,
    ModelUvCacheSizeWalkRequest,
)


class HandlerUvCacheSizeWalk:
    """``handle(request) -> result``: one ``uv cache size`` on the last ``walk_cpus`` CPUs this process may use."""

    def handle(self, request: ModelUvCacheSizeWalkRequest) -> ModelUvCacheSizeWalk:
        if not shutil.which("taskset"):
            raise OSError("size_walk_threads is declared and taskset is not installed")
        if not shutil.which("ionice"):
            raise OSError("size_walk_threads is declared and ionice is not installed")
        allowed = sorted(os.sched_getaffinity(0))[-request.walk_cpus :]
        argv = [
            "ionice",
            "-c3",
            "taskset",
            "-c",
            ",".join(str(cpu) for cpu in allowed),
            request.uv_binary,
            "cache",
            "size",
            "--cache-dir",
            request.cache_dir,
        ]
        try:
            proc = subprocess.run(
                argv,
                check=False,
                capture_output=True,
                text=True,
                timeout=request.timeout_s,
            )
        except subprocess.TimeoutExpired:
            raise NotFinishedError(
                f"{request.uv_binary} cache size: no answer in {request.timeout_s:.0f} s"
            ) from None
        if proc.returncode != 0:
            raise OSError(proc.stderr[:200])
        match = re.search(r"\d+", proc.stdout)
        if not match:
            raise OSError("no integer in uv cache size output")
        return ModelUvCacheSizeWalk(bytes=int(match.group(0)))
