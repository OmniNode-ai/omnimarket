# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The parts of one hand-over check that run side by side (OMN-28204).

Each part answers the reds it found. A red test or hook is read again on the base: what is red
there too is not this change's. A hook reads the whole change as a commit would: the base checked
out in a scratch tree with the change staged, because the hooks compare the index with HEAD.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping, Sequence
from functools import cached_property
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple

import yaml

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdRepositoryChecks,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
    CannotCheckError,
)

# pytest's summary line: the test's id, which may hold spaces, then " - " and the message.
_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", re.MULTILINE)
_LOCAL_DONE_GATE = "local_done_gate"
_TEST_CHECK = "test_passes"
# A shell's exit codes for a command it could not start.
_NOT_STARTED = (126, 127)


class Red(NamedTuple):
    """One refusal of the change: the item's name and the end of its output."""

    item: str
    tail: str


class ChangeParts:
    """The commands of one change, in the job's own environment and in two scratch trees."""

    def __init__(
        self,
        runner: BoundedCommands,
        base: str,
        checks: ModelRsdRepositoryChecks,
        scratch: Path,
        notes: list[str],
    ) -> None:
        self.runner = runner
        self.base = base
        self.checks = checks
        self.notes = notes
        self._scratch = scratch
        self._lock = Lock()
        venv = runner.root / ".venv" / "bin" / "python"
        self.python = str(venv) if venv.is_file() else sys.executable

    @property
    def _env(self) -> Mapping[str, str]:
        """The job's environment for a command started in another tree: used as it is, never synced."""
        venv = self.runner.root / ".venv"
        if not venv.is_dir():
            return {}
        return {"UV_PROJECT_ENVIRONMENT": str(venv), "UV_NO_SYNC": "1"}

    @cached_property
    def _staged_tree(self) -> Path:
        tree = self.runner.git("rev-parse", "HEAD^{tree}")
        path = self._tree("staged")
        self.runner.git("read-tree", "-m", "-u", "HEAD", tree, cwd=path)
        return path

    @cached_property
    def _base_tree(self) -> Path:
        return self._tree("base")

    def _tree(self, name: str) -> Path:
        path = self._scratch / name
        self.runner.git("worktree", "add", "-q", "--detach", str(path), self.base)
        return path

    def close(self) -> None:
        """Remove the scratch trees, also when the time limit has passed."""
        for name in ("staged", "base"):
            if (self._scratch / name).exists():
                self.runner.git_unbounded(
                    "worktree", "remove", "--force", str(self._scratch / name)
                )

    def prepare(self) -> None:
        """The scratch tree every hook reads, made once before the parts start."""
        if self.checks.hooks:
            _ = self._staged_tree

    def hook(self, hook_id: str) -> list[Red]:
        """One hook of the repository's own configuration that no commit runs and CI does."""
        code, output = self._run_hook(hook_id, self._staged_tree)
        if code == 0:
            return []
        if "No hook with id" in output:
            self.notes.append(f"hook {hook_id}: not in this change's configuration")
            return []
        if "- hook id:" not in output:
            raise CannotCheckError(
                f"hook {hook_id} did not run: {self.runner.tail(output)}"
            )
        with self._lock:
            base_code, _ = self._run_hook(hook_id, self._base_tree, "--all-files")
        return self._own(hook_id, output, red_on_base=base_code != 0)

    def _run_hook(self, hook_id: str, tree: Path, *extra: str) -> tuple[int, str]:
        return self.runner.run(
            [
                self.python,
                "-m",
                "pre_commit",
                "run",
                hook_id,
                "--hook-stage",
                self.checks.hook_stage,
                "--color",
                "never",
                *extra,
            ],
            f"hook {hook_id}",
            cwd=tree,
            env=self._env,
        )

    def command(self, name: str, argv: Sequence[str]) -> list[Red]:
        """One check CI runs as a command of its own; ``{python}`` and ``{base}`` are filled in."""
        filled = [a.format(python=self.python, base=self.base) for a in argv]
        code, output = self.runner.run(filled, name, env=self._env)
        if code == 0:
            return []
        if code != 1:
            raise CannotCheckError(f"{name} exited {code}: {self.runner.tail(output)}")
        with self._lock:
            base_code, on_base = self.runner.run(
                filled, name, cwd=self._base_tree, env=self._env
            )
        # Such a check prints its whole reading of the tree; what the base does not print is new.
        known = set(on_base.splitlines())
        new = [line for line in output.splitlines() if line not in known]
        return self._own(
            name,
            "\n".join(new[: self.runner.tail_lines]) or output,
            red_on_base=base_code != 0,
        )

    def _own(self, item: str, output: str, *, red_on_base: bool) -> list[Red]:
        if red_on_base:
            self.notes.append(f"{item}: red on the base too, not this change's")
            return []
        return [Red(item, self.runner.tail(output))]

    def tests(self, files: Sequence[str]) -> list[Red]:
        """The given test files in one process; a test that is red on the base too is not counted."""
        code, output = self._pytest(files, self.runner.root)
        if code == 0:
            return []
        failed = list(dict.fromkeys(_FAILED_TEST.findall(output)))
        if not failed:
            raise CannotCheckError(
                f"pytest exited {code} and named no failing test: {self.runner.tail(output)}"
            )
        with self._lock:
            red_files = {test.split("::")[0] for test in failed}
            there = [
                asked
                for asked in files
                if (file := asked.split("::")[0]) in red_files
                and (self._base_tree / file).is_file()
            ]
            on_base = self._pytest(there, self._base_tree)[1] if there else ""
        red_there = set(_FAILED_TEST.findall(on_base))
        for test in failed:
            if test in red_there:
                self.notes.append(f"{test}: red on the base too, not this change's")
        return [
            Red(test, self.runner.tail(output))
            for test in failed
            if test not in red_there
        ]

    def _pytest(self, tests: Sequence[str], tree: Path) -> tuple[int, str]:
        return self.runner.run(
            [
                self.python,
                "-m",
                "pytest",
                *tests,
                "-q",
                "-p",
                "no:cacheprovider",
                *self.checks.pytest_args,
            ],
            "tests",
            cwd=tree,
            env=self._env,
        )

    def evidence(self, item: str, value: str) -> list[Red]:
        """One evidence command the change adds to its contract, run in the job's worktree."""
        code, output = self.runner.run(
            ["bash", "-c", value], f"evidence {item}", env=self._env
        )
        if code == 0:
            return []
        if code in _NOT_STARTED:
            raise CannotCheckError(
                f"evidence item did not run: {item}: {output[-300:]}"
            )
        return [Red(item, self.runner.tail(output))]

    def evidence_tests(self, contract: str) -> list[tuple[str, str]]:
        """The test commands of the evidence items the change adds or edits.

        An item the change leaves alone passed before it. A check of another type reads a live
        system or the forge: CI runs it.
        """
        code, before = self.runner.run(
            ["git", "-C", str(self.runner.root), "show", f"{self.base}:{contract}"],
            "git show",
        )
        text = (self.runner.root / contract).read_text(encoding="utf-8")
        old = _evidence_of(before) if code == 0 else []
        commands: list[tuple[str, str]] = []
        for item in _evidence_of(text):
            if item in old:
                continue
            name = str(item.get("id"))
            if item.get("execution_scope") == _LOCAL_DONE_GATE:
                self.notes.append(f"{name}: local Done gate item, not run")
                continue
            for check in item.get("checks") or ():
                value = check.get("check_value")
                here = check.get("cwd") in (None, ".")
                if (
                    check.get("check_type") == _TEST_CHECK
                    and here
                    and isinstance(value, str)
                ):
                    commands.append((name, value))
                else:
                    self.notes.append(f"{name}: not a test of this tree, left to CI")
        return commands


def _evidence_of(text: str) -> list[dict[str, Any]]:
    document = yaml.safe_load(text) or {}
    return [i for i in document.get("dod_evidence") or () if isinstance(i, dict)]
