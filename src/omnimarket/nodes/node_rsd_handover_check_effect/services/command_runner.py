# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Commands of one hand-over check: at most ``workers`` at a time, all under one time limit (OMN-28204)."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path

from omnimarket.nodes.node_dod_verify.services.dispatch_budget import DispatchBudget

# Variables that would point the job's repository at this process's interpreter or git tree.
_DROPPED_ENV = (
    "VIRTUAL_ENV",
    "PYTHONPATH",
    "UV_PROJECT_ENVIRONMENT",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
)


class CannotCheckError(Exception):
    """A check could not run; the message is the verdict's ``why``."""


class TimeLimitError(CannotCheckError):
    """The time limit passed; what had not run by then is left to CI."""


class NotReadyError(Exception):
    """A check refused the change: ``item`` names it and ``tail`` is the end of its output."""

    def __init__(self, item: str, tail: str) -> None:
        super().__init__(item)
        self.item = item
        self.tail = tail


class CommandRunner:
    """Runs argument lists in the worktree; a command's whole process group dies at the time limit."""

    def __init__(
        self, root: Path, budget: DispatchBudget, workers: int, tail_lines: int
    ) -> None:
        self.root = root
        self.budget = budget
        self.workers = workers
        self.tail_lines = tail_lines
        self._slots = threading.BoundedSemaphore(workers)

    def tail(self, output: str) -> str:
        return "\n".join(output.rstrip().splitlines()[-self.tail_lines :])

    def git(self, *args: str, cwd: Path | None = None) -> str:
        code, output = self.run(
            ["git", "-C", str(cwd or self.root), *args], f"git {args[0]}"
        )
        if code != 0:
            raise CannotCheckError(
                f"git {' '.join(args)} exited {code}: {output[-300:]}"
            )
        return output.strip()

    def git_unbounded(self, *args: str) -> None:
        """A clean-up that runs whatever the time limit says; its failure changes no verdict."""
        unset = [arg for name in _DROPPED_ENV for arg in ("-u", name)]
        subprocess.run(
            ["env", *unset, "git", "-C", str(self.root), *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )

    def run(
        self,
        argv: Sequence[str],
        label: str,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[int, str]:
        """One command's exit code and its output, standard error included."""
        if self.budget.exhausted():
            raise TimeLimitError(f"time limit passed before the {label}")
        with self._slots:
            if self.budget.exhausted():
                raise TimeLimitError(f"time limit passed before the {label}")
            return self._start(argv, label, cwd or self.root, env or {})

    def _start(
        self, argv: Sequence[str], label: str, cwd: Path, env: Mapping[str, str]
    ) -> tuple[int, str]:
        unset = [arg for name in _DROPPED_ENV for arg in ("-u", name)]
        assigned = [f"{name}={value}" for name, value in env.items()]
        try:
            proc = subprocess.Popen(
                ["env", *unset, *assigned, *argv],
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        except OSError as exc:
            raise CannotCheckError(f"the {label} command was refused: {exc}") from None
        try:
            output, _ = proc.communicate(timeout=self.budget.remaining_s())
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise TimeLimitError(f"time limit passed during the {label}") from None
        return proc.returncode, output
