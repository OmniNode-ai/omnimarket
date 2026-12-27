# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The live subprocess, HTTP and host effects of the client install check (OMN-27909)."""

from __future__ import annotations

import platform
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from pathlib import Path

from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_client_install_resolve_effect.protocols.client_install_runtime import (
    ProcessResult,
)


class SubprocessInstallRuntime:
    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        timeout: int,
    ) -> ProcessResult:
        try:
            done = subprocess.run(
                list(argv),
                env=dict(env),
                cwd=cwd,
                timeout=timeout,
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
            )
        except subprocess.TimeoutExpired:
            return ProcessResult(124, "", f"timed out after {timeout} s")
        except OSError as exc:
            return ProcessResult(127, "", str(exc))
        return ProcessResult(done.returncode, done.stdout, done.stderr)

    def fetch(self, url: str, *, timeout: int) -> tuple[int | None, str]:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, ""
        except (urllib.error.URLError, OSError) as exc:
            return None, str(exc)

    def host(self) -> tuple[str, str]:
        return sys.platform, platform.machine()

    def environment(self) -> Mapping[str, str]:
        return process_environment()
