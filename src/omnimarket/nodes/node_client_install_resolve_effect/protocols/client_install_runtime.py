# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The effects of the client install check, injected into its handler (OMN-27909)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, Protocol


class ProcessResult(NamedTuple):
    exit_code: int
    stdout: str
    stderr: str


class ProtocolClientInstallRuntime(Protocol):
    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        timeout: int,
    ) -> ProcessResult: ...

    def fetch(self, url: str, *, timeout: int) -> tuple[int | None, str]:
        """HTTP status and body; status None on a transport failure."""
        ...

    def host(self) -> tuple[str, str]:
        """``sys.platform`` and the machine."""
        ...

    def environment(self) -> Mapping[str, str]: ...
