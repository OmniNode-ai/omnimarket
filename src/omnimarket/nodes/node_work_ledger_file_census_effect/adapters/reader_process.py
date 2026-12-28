# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Real processes for the reader run (OMN-27896): no shell, and a ledger path that names no file."""

from __future__ import annotations

import os
import signal
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.nodes.node_work_ledger_file_census_effect.models.model_reader_run import (
    ModelReaderProcessOutcome,
)

_MISSING_NAME = "no-such-ledger-file.md"


class SystemReaderClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class SubprocessReaderProcess:
    """Starts a command in ``<root>/<repository>``; the missing path sits in a fresh, empty directory."""

    def __init__(
        self,
        root: Path,
        directory_of: Mapping[str, str] | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._root = root
        self._directory_of = dict(directory_of or {})
        self._environ = environ

    def run(
        self,
        repository: str,
        argv: Sequence[str],
        missing_path_variables: Sequence[str],
        timeout_seconds: float,
    ) -> ModelReaderProcessOutcome:
        env = scrub_git_location_env(self._environ)
        with tempfile.TemporaryDirectory() as scratch:
            for variable in missing_path_variables:
                env[variable] = str(Path(scratch) / _MISSING_NAME)
            try:
                # a session of its own, so a timeout ends the command's children too
                process = subprocess.Popen(
                    list(argv),
                    cwd=self._root / self._directory_of.get(repository, repository),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    errors="replace",
                    start_new_session=True,
                )
            except OSError as exc:
                return ModelReaderProcessOutcome(started=False, stderr=str(exc))
            try:
                stdout, stderr = process.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                stdout, stderr = process.communicate()
                return ModelReaderProcessOutcome(
                    started=True, timed_out=True, stdout=stdout, stderr=stderr
                )
        return ModelReaderProcessOutcome(
            started=True,
            exit_code=process.returncode,
            stdout=stdout,
            stderr=stderr,
        )
