# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An empty home with a clean environment for one try of a release (OMN-26620 AC238).

A release must work on a computer that never had onex, so nothing of whoever started the
run is handed to the commands.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
from collections.abc import Callable
from pathlib import Path

from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.nodes.node_onex_release_parts_effect.handlers.release_parts_common import (
    BOUNDS,
    ReleaseRefusedError,
)


class Home:
    """An empty home with a clean environment, as on a computer that never had onex."""

    def __init__(
        self,
        work: Path,
        name: str,
        uv: str,
        pypi: bool,
        index_url: str,
        limit: float,
        tell: Callable[[str], None],
    ) -> None:
        self.path = work / name
        self.limit = limit
        self.tell = tell
        tools = self.path / "path"
        tools.mkdir(parents=True)
        (self.path / "tmp").mkdir()
        (tools / "uv").symlink_to(uv)
        self.env = {
            "HOME": str(self.path),
            "PATH": f"{self.path / '.local/bin'}:{tools}:/usr/bin:/bin",
            "SHELL": "/bin/bash",
            "LANG": "C.UTF-8",
            "TMPDIR": str(self.path / "tmp"),
        }
        # Only where Python lies; it says nothing about where packages come from.
        if pythons := terminal_environment().get("UV_PYTHON_INSTALL_DIR"):
            self.env["UV_PYTHON_INSTALL_DIR"] = pythons
        # Another index than PyPI is for the tests alone. An onex that reads lists takes
        # uv's own settings as a company's, so on a release nothing is set.
        self.index_env = (
            {}
            if pypi
            else {"UV_DEFAULT_INDEX": f"{index_url.removesuffix('/pypi')}/simple"}
        )

    def run(
        self,
        what: str,
        *command: str,
        check: bool = True,
        env: dict[str, str] | None = None,
    ) -> str:
        """Run one command to its end within the time limit; what it said."""
        process = subprocess.Popen(
            command,
            cwd=self.path,
            env={**self.env, **self.index_env, **(env or {})},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        try:
            said = process.communicate(timeout=self.limit)[0]
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            said = process.communicate()[0]
            raise ReleaseRefusedError(
                f"{what} took longer than {self.limit:.0f} seconds.\n{said}"
                f"{self._log()}"
            ) from None
        if check and process.returncode != 0:
            raise ReleaseRefusedError(
                f"{what} failed with exit {process.returncode}.\n{said}{self._log()}"
            )
        return said

    def _log(self) -> str:
        log = self.path / ".onex/install.log"
        if not log.is_file():
            return ""
        lines = log.read_text(errors="replace").splitlines()
        return "\ninstall.log:\n" + "\n".join(lines[-BOUNDS["log_lines"] :])

    def names(self, what: str, version: str, before: str = "") -> None:
        """``onex --version`` must name the version."""
        onex = str(self.path / ".local/bin/onex")
        said = self.run(f"onex --version after {what}", onex, "--version")
        if not re.search(rf"(?<![\d.]){re.escape(version)}(?!\.?\w)", said):
            raise ReleaseRefusedError(
                f"After {what}, onex --version does not name {version}. It said:\n"
                f"{said}\nBefore that:\n{before}{self._log()}"
            )
        self.tell(f"{what}: onex --version says {said.strip()}")
