# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The parts of one hand-over check that run side by side (OMN-28204).

Each part answers the reds it found. A red test or hook is read again on the base: what is red
there too is not this change's. A test the change offers as evidence is the other way round: it
must fail on the base with the change's test files, or it does not show the change. A hook reads the whole change as a commit would: the base checked
out in a scratch tree with the change staged, because the hooks compare the index with HEAD.
"""

from __future__ import annotations

import os
import re
import shlex
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping, Sequence
from functools import cached_property, partial
from pathlib import Path
from threading import Lock
from typing import Any, NamedTuple
from uuid import uuid4

import yaml

from omnimarket.delegated_test_loop.must_fail_control import (
    ModelMustFailRunRequest,
    ModelMustFailRunResult,
    declared_impossible,
    evaluate_must_fail_control,
    is_test_side_path,
)
from omnimarket.delegated_test_loop.must_fail_models import (
    EnumMustFailControlOutcome,
    ModelPrChangedFile,
    ModelPrDiffFacts,
)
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
# A command holding one of these is a shell script, not one pytest run to repeat elsewhere.
_SHELL_SYNTAX = re.compile(r"[$`;&|<>\n]")
# ``uv run`` flags that only describe the job's own environment: behind them the
# job interpreter still runs pytest, as it does with no ``uv run`` at all.
_UV_RUN_FLAGS = ("--frozen", "--offline", "--no-sync", "--locked")
# ``uv run`` flags that set the run's environment up, with no value ...
_UV_RUN_ENVIRONMENT_FLAGS = ("--no-project", "--isolated", "--all-extras")
# ... and with one value each, as ``--flag value`` or ``--flag=value``.
_UV_RUN_VALUED_FLAGS = (
    "--with",
    "--with-requirements",
    "--python",
    "--extra",
    "--group",
)
# The control takes a list of changed test files. The item's own pytest arguments, which may select
# by ``-k`` or name a directory or an unchanged file, stand behind this one name instead.
_SELECTION = "tests/evidence_selection.py"
# git's status letters of a file the head holds; any other letter is read as a removal.
_STATUS = {"A": "added", "M": "modified", "T": "changed"}


class PytestRun(NamedTuple):
    """The one pytest run a command holds: its own launcher, and its arguments."""

    launcher: tuple[str, ...] | None
    arguments: list[str]


def pytest_run(command: str) -> PytestRun | None:
    """The pytest run a command holds, else None: not one pytest run to repeat.

    ``launcher`` is None when the job interpreter runs pytest itself (a bare
    ``pytest``, ``python [-B] -m pytest``, or ``uv run`` with none of the
    environment flags); with ``uv run`` environment flags it is the command's
    own tokens up to and including ``pytest``.
    """
    if _SHELL_SYNTAX.search(command):
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    launcher: tuple[str, ...] | None = None
    if tokens[:2] == ["uv", "run"]:
        cut, environment = 2, False
        while cut < len(tokens):
            flag = tokens[cut]
            if flag in _UV_RUN_FLAGS:
                cut += 1
            elif flag in _UV_RUN_ENVIRONMENT_FLAGS:
                environment, cut = True, cut + 1
            elif flag.split("=", 1)[0] in _UV_RUN_VALUED_FLAGS:
                environment, cut = True, cut + (1 if "=" in flag else 2)
            else:
                break
        if cut >= len(tokens) or tokens[cut].startswith("-"):
            return None
        if environment:
            launcher = tuple(tokens[:cut])
        tokens = tokens[cut:]
    interpreter: list[str] = []
    if tokens and Path(tokens[0]).name.startswith("python"):
        interpreter = [tokens[0]]
        tokens = tokens[1:]
        if tokens[:1] == ["-B"]:
            interpreter.append("-B")
            tokens = tokens[1:]
        if tokens[:1] != ["-m"]:
            return None
        interpreter.append("-m")
        tokens = tokens[1:]
    if not tokens or tokens[0] != "pytest":
        return None
    return PytestRun(
        None if launcher is None else (*launcher, *interpreter, "pytest"),
        tokens[1:],
    )


def junit_cases(junit_xml: str, test_id: str) -> list[ET.Element]:
    """The report's cases of one node id, every parameter of it when it names none."""
    head, bracket, case_id = test_id.partition("[")
    path, *names = head.split("::")
    if not names:
        return []
    classname = ".".join([path.removesuffix(".py").replace("/", "."), *names[:-1]])
    wanted = names[-1] + bracket + case_id
    return [
        case
        for case in ET.fromstring(junit_xml).iter("testcase")
        if case.get("classname") == classname
        and wanted
        in (case.get("name") or "", (case.get("name") or "").partition("[")[0])
    ]


class Red(NamedTuple):
    """One refusal of the change: the item's name and the end of its output."""

    item: str
    tail: str


class ChangeParts:
    """The commands of one change, in the job's own environment and in scratch trees."""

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
        self._items: dict[str, dict[str, Any]] = {}
        self._shadow: str | None = None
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

    @cached_property
    def _control_tree(self) -> Path:
        """The base with the change's test files, apart from the tree the base reds are read on."""
        path = self._tree("control")
        overlay = [
            f.path
            for f in self._diff_facts.changed_files
            if f.status != "removed" and is_test_side_path(f.path)
        ]
        if overlay:
            head = self.runner.git("rev-parse", "HEAD")
            self.runner.git("checkout", "-q", head, "--", *overlay, cwd=path)
        self._shadow = self.shadowed_in(path)
        return path

    @cached_property
    def _diff_facts(self) -> ModelPrDiffFacts:
        """The change as the control reads it; the ticket's contract is not the thing under test."""
        listed = self.runner.git(
            "diff", "--name-status", "--no-renames", self.base, "HEAD"
        )
        return ModelPrDiffFacts(
            repo=self._repository,
            pr_number=0,
            merge_commit_sha=self.runner.git("rev-parse", "HEAD"),
            parent_commit_sha=self.base,
            changed_files=tuple(
                ModelPrChangedFile(path=path, status=_STATUS.get(status, "removed"))
                for status, path in (
                    line.split("\t", 1) for line in listed.splitlines()
                )
                if not path.startswith("contracts/")
            ),
        )

    @cached_property
    def _repository(self) -> str:
        url = self.runner.git("remote", "get-url", "origin")
        return url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")

    def control_env(self, tree: Path) -> dict[str, str]:
        """The control's import path: the earlier tree before the job's editable install."""
        src = tree / "src"
        roots = [src, tree] if src.is_dir() else [tree]
        return {**self._env, "PYTHONPATH": os.pathsep.join(map(str, roots))}

    def shadowed_in(self, tree: Path) -> str | None:
        """Why the control tree's package would not be the one imported, else None."""
        src = tree / "src"
        packages = sorted(
            p.name for p in src.glob("*") if (p / "__init__.py").is_file()
        )
        if not packages:
            return None
        probe = (
            "import importlib,sys;print(importlib.import_module(sys.argv[1]).__file__)"
        )
        code, output = self.runner.run(
            [self.python, "-c", probe, packages[0]],
            "base control import probe",
            cwd=tree,
            env=self.control_env(tree),
        )
        lines = output.strip().splitlines()
        if code == 0 and lines and Path(lines[-1]).resolve().is_relative_to(tree):
            return None
        return f"{packages[0]} does not import from the base tree: {self.runner.tail(output)}"

    def _tree(self, name: str) -> Path:
        path = self._scratch / name
        self.runner.git("worktree", "add", "-q", "--detach", str(path), self.base)
        return path

    def close(self) -> None:
        """Remove the scratch trees, also when the time limit has passed."""
        for name in ("staged", "base", "control"):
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
        report = self._scratch / f"tests-{uuid4().hex}.xml"
        code, output = self._pytest(files, self.runner.root, f"--junitxml={report}")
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
        xml = report.read_text(encoding="utf-8") if report.is_file() else ""
        return [
            Red(test, self._own_text(xml, test))
            for test in failed
            if test not in red_there
        ]

    def _own_text(self, junit_xml: str, test_id: str) -> str:
        """The end of this test's own failure; never the text of the run or of another test."""
        texts = [
            problem.text or problem.get("message") or ""
            for case in (junit_cases(junit_xml, test_id) if junit_xml else ())
            for problem in case
            if problem.tag in ("failure", "error")
        ]
        if not texts:
            return f"the run of {test_id} ended in an error; it has no text of its own"
        return self.runner.tail("\n".join(texts))

    def _pytest(self, tests: Sequence[str], tree: Path, *extra: str) -> tuple[int, str]:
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
                *extra,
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
            return self._must_fail_at_base(item, value)
        if code in _NOT_STARTED:
            raise CannotCheckError(
                f"evidence item did not run: {item}: {output[-300:]}"
            )
        return [Red(item, self.runner.tail(output))]

    def _must_fail_at_base(self, item: str, value: str) -> list[Red]:
        """The must-fail control of one evidence command that passed at the head."""
        run = pytest_run(value)
        if run is None:
            declared = declared_impossible(
                str(self._items[item].get("description") or "")
            )
            if declared is None:
                raise CannotCheckError(
                    f"no control on the base for {item}: not one pytest run "
                    "that can be repeated there"
                )
            kind, reason = declared
            self.notes.append(
                f"{item}: not one pytest run; control impossible ({kind}): {reason}"
            )
            return []
        with self._lock:
            tree, facts = self._control_tree, self._diff_facts
        control = evaluate_must_fail_control(
            item=self._items[item],
            command=f"pytest {_SELECTION} -q",
            facts=facts.model_copy(
                update={
                    "changed_files": (
                        *facts.changed_files,
                        ModelPrChangedFile(path=_SELECTION, status="modified"),
                    )
                }
            ),
            runner=_ControlRun(partial(self.control_run, run)),
            repo_dir=tree,
            timeout_seconds=max(1, int(self.runner.budget.remaining_s())),
        )
        if control.outcome is EnumMustFailControlOutcome.VACUOUS:
            return [
                Red(
                    item,
                    f"{value}\npasses on the merge base with this change's test files, "
                    "so it does not show the change",
                )
            ]
        if control.outcome is EnumMustFailControlOutcome.UNAVAILABLE:
            raise CannotCheckError(
                f"no control on the base for {item}: {self._shadow or control.reason}"
            )
        self.notes.append(f"{item}: base control {control.outcome}: {control.reason}")
        return []

    def control_run(
        self, run: PytestRun, request: ModelMustFailRunRequest
    ) -> ModelMustFailRunResult:
        """The item's own pytest run in the control tree, by its own launcher."""
        if self._shadow is not None:
            return ModelMustFailRunResult(detail=self._shadow[:300])
        report = self._scratch / f"control-{uuid4().hex}.xml"
        code, _ = self.runner.run(
            [
                *(run.launcher or (self.python, "-m", "pytest")),
                *run.arguments,
                "-p",
                "no:cacheprovider",
                f"--junitxml={report}",
            ],
            "base control",
            cwd=request.repo_dir,
            env={
                **self._env,
                "PYTHONPATH": self.control_env(request.repo_dir)["PYTHONPATH"],
            },
        )
        xml = report.read_text(encoding="utf-8") if report.is_file() else ""
        return ModelMustFailRunResult(junit_xml=xml, exit_code=code)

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
            self._items[name] = item
            if item.get("execution_scope") == _LOCAL_DONE_GATE:
                self.notes.append(f"{name}: local Done gate item, not run")
                continue
            for check in item.get("checks") or ():
                value = check.get("check_value")
                cwd = check.get("cwd")
                # ``${OMNI_HOME}/<this repository>`` is the job's own tree, as CI reads it.
                here = cwd in (None, ".") or cwd == f"${{OMNI_HOME}}/{self._repository}"
                if (
                    check.get("check_type") == _TEST_CHECK
                    and here
                    and isinstance(value, str)
                ):
                    commands.append((name, value))
                else:
                    self.notes.append(f"{name}: not a test of this tree, left to CI")
        return commands


class _ControlRun(NamedTuple):
    """The control's runner (``ProtocolMustFailTreeRunner``) over this check's control tree."""

    handle: Callable[[ModelMustFailRunRequest], ModelMustFailRunResult]


def _evidence_of(text: str) -> list[dict[str, Any]]:
    document = yaml.safe_load(text) or {}
    return [i for i in document.get("dod_evidence") or () if isinstance(i, dict)]
