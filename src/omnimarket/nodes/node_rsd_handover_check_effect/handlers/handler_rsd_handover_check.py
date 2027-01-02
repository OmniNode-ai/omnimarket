# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the repository's own checks at the pushed commit, before the hand-over (OMN-28204).

What runs is the part of CI that one job can carry, the checks that returned most changes first: the
contract's static checks, the hooks and commands only CI runs, the evidence the change adds, and the
tests of the CI selection that read every change or name a changed file. CI runs the rest, and the
notes say how much that is. A red that the base shows too is not this change's.

A test command is a ``pytest`` call in a workflow, including local reusable workflows, composite
actions and shell scripts. Each is ran, owed or not for this change (OMN-28795). It is not for this change
only when a condition was read and is false. It is ran only when every condition was read and the
runs of this head held every test it names. All else is owed: a workflow, a condition or a command
line that cannot be read is never taken as absent.

Anything that cannot run, is refused or passes the time limit is CANNOT-CHECK, never READY; it says
nothing about the change and stops no hand-over.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from functools import partial
from pathlib import Path
from typing import NamedTuple, TypeGuard
from uuid import uuid4

import yaml
from omnibase_core.models.ticket.model_contract_delivered_by import (
    AC_LABEL_RE,
    ModelContractDeliveredBy,
)
from pydantic import ValidationError

from omnimarket.delegated_test_loop.must_fail_control import (
    ModelMustFailRunRequest,
    ModelMustFailRunResult,
)
from omnimarket.handlers.ledger_row_parser import (
    LedgerRowRefusalError,
    parse_ledger_row,
)
from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_topics
from omnimarket.handlers.work_ledger_text import ledger_order_key
from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.models.scm import ModelScmTopics
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    DeliveredBy,
    delivered_by_entries,
    parse_change,
)
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    requirements_by_label,
)
from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
    BusTicketReader,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DispatchBudget,
    clamp_to_budget,
    dispatch_budget,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    judge_sets,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_parse import (
    UnreadableError,
    read_header,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_rules import (
    readable,
    scope_codes,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_clause_faults import (
    ModelClauseFaultRequest,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdBoundaryExample,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
    ModelRsdOwedTest,
    ModelRsdRepositoryChecks,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_hosted_command import (
    EnumHostedCommandState,
    ModelRsdHostedCommand,
    ModelRsdRanTests,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_recorded_contract_read import (
    ModelRsdRecordedContractRequest,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
    CannotCheckError,
    NotReadyError,
    TimeLimitError,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    ChangeParts,
    PytestRun,
    Red,
    junit_cases,
    pytest_run,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.clause_faults import (
    ClauseFaultReading,
    _Copy,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.criteria_at_head import (
    check_criteria_at_head,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.repository_tests import (
    _IMPORT_S,
    _UNTIMED_S,
    ADJACENCY,
    DURATIONS,
    _names_of,
    is_test_file,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.run_facts_plugin import (
    CAUSES_PROPERTY as _CAUSES_PROPERTY,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.run_facts_plugin import (
    COUNT_FILE,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.run_facts_plugin import (
    PROPERTY as _RAISED_PROPERTY,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.same_red import (
    EnumSameRed,
    FailureRead,
    drop_incidental,
    judge_same_red,
)
from omnimarket.occ_contract_pin import canonical_ac_label

# A part's name, its run and what it selects: a pass is remembered for exactly these.
Part = tuple[str, Callable[[], list[Red]], Sequence[str]]
# What the selection and the judging of a part mean; another one takes no earlier pass over.
_SELECTION_VERSION = "selection-7"
_NODES = "omnimarket.nodes."
_RECORDED_READ_MODULE = (
    f"{_NODES}node_rsd_handover_check_effect.runtime_rsd_recorded_contract_read"
)
_BINDS_MODULE = f"{_NODES}node_dod_evidence_binds_check_compute"

# The two late gates (OMN-28852 AC1): the deployment-fact gate against the merge base, and
# the CI check for handlers nothing imports. Both are reused as they stand; this check only
# asks them and names their exit. A repository that holds neither says so and is never red
# for it.
_FACT_GATE_MODULE = f"{_NODES}node_deployment_fact_gate_effect"
_FACT_GATE_ENTRY = "src/omnimarket/nodes/node_deployment_fact_gate_effect/__init__.py"
_UNIMPORTED_SCRIPT = "scripts/ci/check_unimported_handlers.py"
_FACT_GATE_NAME = "deployment-fact-gate"
_UNIMPORTED_NAME = "check-unimported-handlers"
# The environment this check runs the change's tests in, whose own bytes are judged.
_ENVIRONMENT = ".venv"


# Variables a hook exports that would point git at another repository than ``-C`` names.
_OWN_TREE = (
    "env",
    *("-u", "GIT_DIR", "-u", "GIT_WORK_TREE"),
    *("-u", "GIT_INDEX_FILE", "-u", "GIT_COMMON_DIR"),
)
# What git says on standard error when it did not read everything it was asked for.
READ_FAILURE = re.compile(
    r"^(error|fatal)\b|could not|unable to|failed to|permission denied|no such file",
    re.IGNORECASE | re.MULTILINE,
)


def split_read(
    argv: Sequence[str], cwd: Path, label: str, time_limit_s: float
) -> tuple[int, str, str]:
    """One command's exit code, standard output and standard error, kept apart."""
    try:
        done = subprocess.run(
            [*_OWN_TREE, *argv],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=clamp_to_budget(time_limit_s),
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TimeLimitError(f"time limit passed during the {label}") from None
    except OSError as exc:
        raise CannotCheckError(f"the {label} command was refused: {exc}") from None
    try:
        out = done.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise CannotCheckError(f"the {label} output is not UTF-8") from None
    return done.returncode, out, done.stderr.decode("utf-8", "replace")


def recorded_seconds(root: Path, uncompleted: list[str]) -> dict[str, float]:
    """The repository's recorded seconds per test file; empty when it keeps none."""
    seconds: dict[str, float] = {}
    for path in (
        root / DURATIONS,
        *sorted((root / DURATIONS.with_suffix(".d")).glob("*.json")),
    ):
        if not path.is_file():
            continue
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            seconds.update(
                {k: float(v) for k, v in document.items() if isinstance(v, int | float)}
            )
        except (OSError, ValueError, AttributeError) as exc:
            name = path.relative_to(root)
            uncompleted.append(f"{name} was not read: {type(exc).__name__}")
    return seconds


def always_run(root: Path, changed: Sequence[str], uncompleted: list[str]) -> set[str]:
    """The paths the selector's map runs for every change, and those a changed path triggers.

    Each entry is judged for itself: one that cannot be used is named and the others still pick.
    """
    if not (root / ADJACENCY).is_file():
        return set()
    try:
        document = yaml.safe_load((root / ADJACENCY).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        uncompleted.append(f"{ADJACENCY} was not read: {type(exc).__name__}")
        return set()
    if not isinstance(document, dict) or not document:
        uncompleted.append(f"{ADJACENCY} is empty or not a mapping")
        return set()
    key = "always_selected_paths"
    entries = [(key, path) for path in _map_list(document, key, uncompleted)]
    key = "path_triggered_selected_paths"
    for number, trigger in enumerate(_map_list(document, key, uncompleted), 1):
        found = trigger if isinstance(trigger, dict) else {}
        globs, selected = found.get("changed_globs"), found.get("selected_paths")
        if not (
            isinstance(globs, list)
            and globs
            and all(isinstance(pattern, str) for pattern in globs)
            and isinstance(selected, list)
        ):
            uncompleted.append(f"{ADJACENCY}: {key} entry {number} is malformed")
        elif any(fnmatchcase(p, pattern) for p in changed for pattern in globs):
            entries += [(f"{key} entry {number}", path) for path in selected]
    return {
        path for where, path in entries if _in_the_tree(path, root, where, uncompleted)
    }


def _map_list(
    document: dict[object, object], key: str, uncompleted: list[str]
) -> list[object]:
    value = document.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        uncompleted.append(f"{ADJACENCY}: {key} is not a list")
        return []
    return value


def _in_the_tree(
    path: object, root: Path, where: str, uncompleted: list[str]
) -> TypeGuard[str]:
    """Whether a mapped path can be used; one that names no test is named."""
    if (
        not isinstance(path, str)
        or not path.strip()
        or not (root / path).resolve().is_relative_to(root.resolve())
    ):
        uncompleted.append(f"{ADJACENCY}: {where}: {path!r} is not a path of the tree")
        return False
    if (root / path).is_dir():
        if not _files(root, {path}, uncompleted):
            uncompleted.append(f"{ADJACENCY}: mapped folder {path} holds no test file")
    elif not (root / path).is_file():
        uncompleted.append(f"{ADJACENCY}: {path} is not in the tree")
        return False
    return True


def _files(root: Path, paths: set[str], uncompleted: list[str]) -> set[str]:
    found: set[str] = set()

    def refused(exc: OSError) -> None:
        uncompleted.append(f"folder {exc.filename} was not read: {exc.strerror}")

    for path in sorted(paths):
        target = root / path
        if target.is_dir():
            for folder, _, names in os.walk(target, onerror=refused):
                found |= {str((Path(folder) / n).relative_to(root)) for n in names}
        elif target.is_file():
            found.add(path)
    return {path for path in found if is_test_file(path)}


def tests_naming(
    root: Path, changed: Sequence[str], uncompleted: list[str], time_limit_s: float
) -> set[str]:
    """The test files that name a changed file by its path or its module, read with ``git grep``."""
    names = _names_of(changed)
    if not names:
        return set()
    patterns = [arg for name in names for arg in ("-e", name)]
    code, output, said = split_read(
        ["git", "-C", str(root), "grep", "-lwF", *patterns, "--", "tests/", "src/"],
        root,
        "git grep",
        time_limit_s,
    )
    if code not in (0, 1) or READ_FAILURE.search(said):
        uncompleted.append(
            f"git grep did not complete (exit {code}): {said.strip()[-300:]}"
        )
    return {path for path in output.splitlines() if is_test_file(path)}


class ChosenTests(NamedTuple):
    """``every`` runs for every change, ``changed`` and ``direct`` for this one; ``left`` is left
    to CI, and ``owed`` names the files of ``left`` that the map or an edited node picked. A
    declared folder carries the files it was expanded to; ``uncompleted`` names each read that did
    not complete and each declared or mapped entry that holds no test."""

    every: tuple[str, ...]
    changed: tuple[str, ...]
    direct: tuple[str, ...]
    left: tuple[str, ...]
    owed: tuple[ModelRsdOwedTest, ...]
    folders: dict[str, tuple[str, ...]]
    cases: tuple[str, ...]
    uncompleted: tuple[str, ...]


class Choice(NamedTuple):
    """Which of the picked files run, which are left and which of those are owed."""

    every: tuple[str, ...]
    changed: tuple[str, ...]
    direct: tuple[str, ...]
    left: tuple[str, ...]
    owed: tuple[str, ...]


def choose_tests(
    *,
    mapped: Collection[str],
    changed_tests: Collection[str],
    naming: Collection[str],
    node_tests: Collection[str],
    declared: Collection[str],
    seconds: Mapping[str, float],
    direct_seconds: float,
    heavy_seconds: float,
    untimed_s: float,
    import_s: float,
) -> Choice:
    """The choice among the picked files, from their recorded seconds and the direct budget.

    The files that name a changed file are chosen first, quickest first; the files of an edited
    node's folders take only what the accepted ones left of the same budget.
    """
    every = set(mapped) - set(declared)
    edited = set(changed_tests) - every - set(declared)
    named = {
        path
        for path in set(naming) - every - edited - set(declared)
        if not path.startswith("tests/integration/")
    }
    node = set(node_tests) - every - edited - set(declared) - named

    def time_of(path: str) -> float:
        return seconds.get(path, untimed_s)

    left = {
        path
        for path in every | edited | named | node
        if time_of(path) > heavy_seconds or path.startswith("tests/integration/")
    }
    spent = 0.0
    direct: list[str] = []
    for group in (named, node):
        accepted: list[str] = []
        for path in sorted(group - left, key=lambda p: (time_of(p), p)):
            cost = time_of(path) + import_s
            if spent + cost > direct_seconds:
                left.add(path)
            else:
                spent += cost
                accepted.append(path)
        direct += sorted(accepted)
    return Choice(
        every=tuple(sorted(every - left)),
        changed=tuple(sorted(edited - left)),
        direct=tuple(direct),
        left=tuple(sorted(left)),
        owed=tuple(sorted(left & (set(mapped) | set(node_tests)))),
    )


def node_test_folders(changed: Sequence[str]) -> set[str]:
    """The two test folders of every node with a changed file."""
    nodes = {
        parts[3]
        for parts in (path.split("/") for path in changed)
        if len(parts) > 4 and parts[0] == "src" and parts[2] == "nodes"
    }
    tops = ("tests/nodes", "tests/unit/nodes")
    return {f"{top}/{node}" for node in nodes for top in tops}


def plan_tests(
    root: Path,
    changed: Sequence[str],
    declared_entries: Sequence[str],
    *,
    direct_seconds: float,
    heavy_seconds: float,
    time_limit_s: float,
) -> ChosenTests:
    """The tests of one change, without a file over the heavy limit and within the direct one."""
    uncompleted: list[str] = []
    seconds = recorded_seconds(root, uncompleted)
    folders: dict[str, tuple[str, ...]] = {}
    cases: list[str] = []
    for entry in declared_entries:
        file = entry.split("::")[0]
        if (root / file).is_dir():
            files = tuple(sorted(_files(root, {file}, uncompleted)))
            if files:
                folders[entry] = files
            else:
                uncompleted.append(f"declared folder {entry} holds no test file")
        elif (root / file).is_file():
            cases.append(entry)
        else:
            uncompleted.append(f"declared entry {entry} is not in the tree")
    declared = {*cases, *(path for files in folders.values() for path in files)}
    choice = choose_tests(
        mapped=_files(root, always_run(root, changed, uncompleted), uncompleted),
        changed_tests=_files(root, set(changed), uncompleted),
        naming=tests_naming(root, changed, uncompleted, time_limit_s),
        node_tests=_files(root, node_test_folders(changed), uncompleted),
        declared=declared,
        seconds=seconds,
        direct_seconds=direct_seconds,
        heavy_seconds=heavy_seconds,
        untimed_s=_UNTIMED_S,
        import_s=_IMPORT_S,
    )
    return ChosenTests(
        every=choice.every,
        changed=choice.changed,
        direct=choice.direct,
        left=choice.left,
        owed=tuple(
            ModelRsdOwedTest(path=path, seconds=seconds.get(path))
            for path in choice.owed
        ),
        folders=folders,
        cases=tuple(cases),
        uncompleted=tuple(dict.fromkeys(uncompleted)),
    )


def folder_shards(
    files: Sequence[str], seconds: Mapping[str, float]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The files of two processes, each sorted: the files of one folder go to one process,
    the slowest folder first, each to the process with fewer recorded seconds."""
    folders: dict[str, list[str]] = {}
    for path in files:
        folders.setdefault(Path(path).parent.as_posix(), []).append(path)
    cost = {
        folder: sum(seconds.get(path, _UNTIMED_S) for path in held)
        for folder, held in folders.items()
    }
    shards: tuple[list[str], list[str]] = ([], [])
    spent = [0.0, 0.0]
    for folder in sorted(folders, key=lambda name: (-cost[name], name)):
        lighter = 1 if spent[1] < spent[0] else 0
        shards[lighter].extend(folders[folder])
        spent[lighter] += cost[folder]
    return tuple(sorted(shards[0])), tuple(sorted(shards[1]))


# pytest's summary line: the test's id, which may hold spaces, then " - " and the message.
_DESELECTED = re.compile(r"\b\d+ deselected\b")
_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR) (.+?)(?: - .*)?$", re.MULTILINE)
_NOT_FOUND = re.compile(r"^ERROR: not found: (.+)$", re.MULTILINE)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# Where a finding stands, which moves with the lines above it; any other number is a finding.
_LOCATION = re.compile(r"(\.[A-Za-z]{1,5}:|\bline )\d+(?::\d+)?")
_RUN_PLUGIN = "rsd_run_facts"
# A process that ended this way never read the tree through.
_CRASHED = ("Traceback (most recent call last)", "No module named")
# pytest's exit codes of a run that finished: all passed, some failed, none collected.
_COMPARABLE = (0, 1, 5)


class PartlyDoneError(CannotCheckError):
    """A run that did not complete beside reds that are confirmed on their own."""

    def __init__(self, message: str, reds: list[Red]) -> None:
        super().__init__(message)
        self.reds = reds


def _run_key(run: PytestRun) -> tuple[tuple[str, ...] | None, tuple[str, ...]]:
    return run.launcher, tuple(run.arguments)


class SplitCommands(BoundedCommands):
    """Keeps standard error apart, so that a diagnostic is never read as a value.

    An evidence command that selects by name is also asked to write its report, which is kept
    for the narrowing of its merge base control.
    """

    def __init__(self, root: Path, budget: DispatchBudget, tail_lines: int) -> None:
        super().__init__(root, budget, tail_lines)
        self.head_reports: dict[
            tuple[tuple[str, ...] | None, tuple[str, ...]], str
        ] = {}

    def run(
        self,
        argv: Sequence[str],
        label: str,
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[int, str]:
        head = None
        if label.startswith("evidence ") and list(argv[:2]) == ["bash", "-c"]:
            head = pytest_run(argv[2])
        # A command with a report of its own is left alone: a pytest its tests start would
        # inherit the request and could write another run's cases into ours.
        if head is None or any(
            a.startswith(("--junitxml", "--junit-xml")) for a in head.arguments
        ):
            return super().run(argv, label, cwd=cwd, env=env)
        with tempfile.TemporaryDirectory(prefix="rsd-head-") as folder:
            report = Path(folder) / "head.xml"
            if not any(a.startswith("-k") for a in head.arguments) or (
                shlex.quote(str(report)) != str(report)
            ):
                return super().run(argv, label, cwd=cwd, env=env)
            asked = f'export PYTEST_ADDOPTS="${{PYTEST_ADDOPTS:-}} --junitxml={report}"'
            script = ["bash", "-c", f"{asked}\n{argv[2]}"]
            code, output = super().run(script, label, cwd=cwd, env=env)
            if code == 0 and report.is_file():
                self.head_reports[_run_key(head)] = report.read_text(encoding="utf-8")
        return code, output

    def git(self, *args: str, cwd: Path | None = None) -> str:
        label = f"git {args[0]}"
        if self.budget.exhausted():
            raise TimeLimitError(f"time limit passed before the {label}")
        proc = subprocess.Popen(
            [*_OWN_TREE, "git", "-C", str(cwd or self.root), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            out, err = proc.communicate(timeout=self.budget.remaining_s())
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise TimeLimitError(f"time limit passed during the {label}") from None
        said = err.decode("utf-8", "replace").strip()
        if proc.returncode != 0 or READ_FAILURE.search(said):
            raise CannotCheckError(
                f"git {' '.join(args)} did not complete (exit {proc.returncode}): "
                f"{said[-300:]}"
            )
        try:
            return out.decode("utf-8").strip()
        except UnicodeDecodeError:
            raise CannotCheckError(f"the {label} output is not UTF-8") from None


# The options a narrowed run may carry. Any other bare option might take the next word as its
# value, so a run with one is left as it is.
_BARE_OPTIONS = frozenset(
    [
        "-q",
        "-qq",
        "-v",
        "-vv",
        "-x",
        "-s",
        "-l",
        "--no-cov",
        "--exitfirst",
        "--strict-markers",
        "--strict-config",
        "--no-header",
        "--continue-on-collection-errors",
    ]
)
_VALUED_OPTIONS = frozenset(
    [
        "-k",
        "-m",
        "-n",
        "-p",
        "-o",
        "-W",
        "--timeout",
        "--tb",
        "--maxfail",
        "--durations",
        "--dist",
    ]
)


def _positionals(arguments: Sequence[str]) -> list[int] | None:
    """Where the paths stand among the arguments; None when an option is not one known here."""
    found: list[int] = []
    value_next = False
    for index, word in enumerate(arguments):
        if value_next:
            value_next = False
        elif word in _VALUED_OPTIONS:
            value_next = True
        elif not word.startswith("-"):
            found.append(index)
        elif not (
            word in _BARE_OPTIONS
            or (word.startswith("--") and "=" in word)
            or (word[:2] in _VALUED_OPTIONS and len(word) > 2)
        ):
            return None
    return found


def narrow_to_selected(
    run: PytestRun, head_xml: str, head_tree: Path, tree: Path
) -> PytestRun:
    """A ``folder -k expression`` run with each folder replaced by the files in it that the head
    run's report names, so the same tests run and the other files are not collected.

    The run is returned as it is when that cannot be read for certain: no report, an option not
    known here, a case that belongs to no file of the paths, or a selected file that ``tree``
    does not hold.
    """
    arguments = run.arguments
    places = _positionals(arguments)
    if not head_xml or places is None or not any(a.startswith("-k") for a in arguments):
        return run
    modules: dict[str, str] = {}
    folders: dict[int, str] = {}
    for index in places:
        path = Path(arguments[index].partition("::")[0])
        if path.is_absolute() or ".." in path.parts:
            return run
        target = head_tree / path
        if target.is_dir():
            folders[index] = path.as_posix()
            found = [p.relative_to(head_tree) for p in target.rglob("*.py")]
        else:
            found = [path]
        for file in found:
            name = file.as_posix()
            modules[name.removesuffix(".py").replace("/", ".")] = name
    selected: set[str] = set()
    for case in ET.fromstring(head_xml).iter("testcase"):
        key = f"{case.get('classname') or case.get('name') or ''}."
        holding = [module for module in modules if key.startswith(f"{module}.")]
        if not holding:
            return run
        selected.add(modules[max(holding, key=len)])
    if not folders or not selected or any(not (tree / f).is_file() for f in selected):
        return run
    narrowed: list[str] = []
    named: set[str] = set()  # paths only: an option or its value may be said again
    for index, word in enumerate(arguments):
        if index not in places:
            narrowed.append(word)
            continue
        paths = [word]
        if index in folders:
            inside = Path(folders[index])
            paths = sorted(f for f in selected if Path(f).is_relative_to(inside))
        narrowed += [path for path in paths if path not in named]
        named.update(paths)
    return PytestRun(run.launcher, narrowed)


def _cases(junit_xml: str, entry: str) -> list[ET.Element]:
    """The report's cases of one selector: a folder, a file or one test."""
    if not junit_xml:
        return []
    if "::" in entry:
        return junit_cases(junit_xml, entry)
    module = entry.rstrip("/").removesuffix(".py").replace("/", ".")
    return [
        case
        for case in ET.fromstring(junit_xml).iter("testcase")
        if f"{case.get('classname') or case.get('name') or ''}.".startswith(
            f"{module}."
        )
    ]


def _ran(case: ET.Element) -> bool:
    skipped = case.find("skipped")
    return skipped is None or skipped.get("type") == "pytest.xfail"


def new_findings(head: str, base: str, folders: Sequence[str]) -> tuple[str, ...]:
    """The head's lines the base does not show, counted: a second of a kind is new."""
    trees = sorted(filter(None, folders), key=len, reverse=True)

    def plain(line: str) -> str:
        text = _ANSI.sub("", line).strip()
        for tree in trees:
            text = text.replace(tree, "<tree>")
        return _LOCATION.sub(r"\1#", drop_incidental(text))

    known = Counter(filter(None, map(plain, base.splitlines())))
    new: list[str] = []
    for line in head.splitlines():
        key = plain(line)
        if not key:
            continue
        if known[key] > 0:
            known[key] -= 1
        else:
            new.append(line)
    return tuple(new)


def ordinary_command(command: str) -> str:
    """The command without the closed form's first two words, else the command itself.

    A command of the closed form is one whose first word is exactly ``env`` and that is made of these
    parts, in this order: ``env PYTHONDONTWRITEBYTECODE=1 uv run``; then nothing or ``--frozen``; then
    ``pytest`` or ``python -m pytest``; then at least one word. Exactly one space stands between two
    words. Nothing stands before the first word or after the last one, not even a space or a line
    break. Each word behind ``pytest`` holds only ASCII letters, digits and the signs
    ``_ . / : , = @ + -``.

    For a command of the closed form the answer is the command without its first two words,
    ``env PYTHONDONTWRITEBYTECODE=1`` and the one space behind them: everything from ``uv`` on stays
    character for character, ``uv run`` and ``--frozen`` included.

    For every other command the answer is the command itself, unchanged, character for character:
    nothing is stripped, re-quoted, re-spaced or shortened. That holds for every command whose first
    word is not exactly ``env``, and for every other command whose first word is: another variable, a
    second variable, another value, an ``env`` option, quoted words, shell signs, patterns, a line
    break, any other ``uv run`` flag, any other interpreter or program, and no word behind ``pytest``.

    The function reads the command's text only: it runs nothing, reads no environment, refuses
    nothing and raises nothing for any text.
    """
    pattern = r"env PYTHONDONTWRITEBYTECODE=1 uv run(?: --frozen)? (?:pytest|python -m pytest) [A-Za-z0-9_./:,=@+\-]+(?: [A-Za-z0-9_./:,=@+\-]+)*"
    if re.fullmatch(pattern, command):
        return command[len("env PYTHONDONTWRITEBYTECODE=1 ") :]
    return command


class _SelectedFileParts(ChangeParts):
    """The merge base control, over only the files the head run selected from."""

    runner: SplitCommands

    def control_run(
        self, run: PytestRun, request: ModelMustFailRunRequest
    ) -> ModelMustFailRunResult:
        report = self.runner.head_reports.get(_run_key(run), "")
        narrowed = narrow_to_selected(run, report, self.runner.root, request.repo_dir)
        if narrowed != run:
            self.notes.append(
                "base control collects only the files the head selected from: "
                + shlex.join(run.arguments)
            )
        return super().control_run(narrowed, request)


class _SelectedFileCopy(_Copy):
    """The fault runs, over only the files the clean run selected from."""

    def __init__(self, runner: BoundedCommands) -> None:
        super().__init__(runner)
        self._selected: dict[
            tuple[tuple[tuple[str, ...] | None, tuple[str, ...]], ...], list[PytestRun]
        ] = {}

    def _run(self, runs: list[PytestRun], limit_s: float) -> tuple[int, str]:
        # The first runs of an item are its clean ones; a fault run only follows a passed one.
        key = tuple(map(_run_key, runs))
        if key in self._selected:
            return super()._run(self._selected[key], limit_s)
        code, xml = super()._run(runs, limit_s)
        if code == 0:
            self._selected[key] = [
                narrow_to_selected(run, xml, self._tree, self._tree) for run in runs
            ]
        return code, xml


class _SelectedFileReading(ClauseFaultReading):
    copy_type = _SelectedFileCopy


# --- the hosted test commands (OMN-28795) ---------------------------------------------------

WORKFLOWS = Path(".github/workflows")
_PR_EVENT = "pull_request"
# The activity types of a pull request that is ready for review.
_READY_TYPES = frozenset({"opened", "synchronize", "reopened", "ready_for_review"})
_SEPARATORS = frozenset({";", ";;", "&", "&&", "|", "||", "|&", "(", ")"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
# Words that may stand before a test command without changing which tests it names.
_PREFIXES = frozenset(
    {"uv", "run", "python", "python3", "-m", "timeout", "exec", "time", "if", "then"}
    | {"else", "do", "!", "{", "nice", "env", "poetry", "uvx", "coverage"}
)
_PREFIX_FLAGS = frozenset(
    {
        "--frozen",
        "--no-sync",
        "--locked",
        "--all-extras",
        "--all-groups",
        "--no-project",
    }
)
_PREFIX_VALUED = frozenset(
    {"--with", "--extra", "--group", "--only-group", "--python", "--project"}
)
_PYTEST_WORD = re.compile(r"(?<![\w.-])pytest(?![\w.-])")
_SHELLS = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
# pytest options whose next word is a value and not a test.
_VALUED = frozenset(
    {"-k", "-m", "-n", "-p", "-o", "-W", "-c", "-r", "--timeout", "--tb", "--maxfail"}
    | {"--durations", "--dist", "--ignore", "--ignore-glob", "--deselect", "--rootdir"}
    | {"--junitxml", "--cov", "--cov-report", "--cov-config", "--splits", "--group"}
    | {"--durations-path", "--splitting-algorithm", "--timeout-method", "--log-level"}
)


# --- the job and step conditions ------------------------------------------------------------

_CONDITION_TOKEN = re.compile(
    r"\s*(&&|\|\||==|!=|!|\(|\)|'(?:[^']|'')*'|[A-Za-z0-9_.\-*]+(?:\(\))?)"
)


def condition(
    text: object, base_branch: str | None, event: str = _PR_EVENT
) -> bool | None:
    """A workflow ``if`` for a ready pull request against the base; None when it cannot be read."""
    if text is None:
        return True
    if isinstance(text, bool):
        return text
    source = str(text).strip()
    if source.startswith("${{") and source.endswith("}}"):
        source = source[3:-2].strip()
    tokens: list[str] = []
    position = 0
    while position < len(source):
        found = _CONDITION_TOKEN.match(source, position)
        if found is None:
            return None
        tokens.append(found.group(1))
        position = found.end()
    facts: dict[str, object] = {
        "github.event_name": event,
        "github.base_ref": "" if event == "push" else base_branch,
        "github.event.pull_request.base.ref": None if event == "push" else base_branch,
        "github.event.pull_request.draft": None if event == "push" else False,
        "true": True,
        "false": False,
        "always()": True,
        "success()": True,
        "cancelled()": False,
    }

    def operand() -> object:
        word = tokens.pop(0)
        if word == "!":
            value = operand()
            return None if value is None else not value
        if word == "(":
            value = either()
            return value if tokens.pop(0) == ")" else None
        if word.startswith("'"):
            return word[1:-1]
        return facts.get(word)

    def compared() -> object:
        left = operand()
        if tokens and tokens[0] in ("==", "!="):
            equal = tokens.pop(0) == "=="
            right = operand()
            if left is None or right is None:
                return None
            return (str(left).lower() == str(right).lower()) is equal
        return left

    def both() -> object:
        values = [compared()]
        while tokens and tokens[0] == "&&":
            tokens.pop(0)
            values.append(compared())
        if len(values) == 1:
            return values[0]
        if any(v is not None and not v for v in values):
            return False
        return None if None in values else True

    def either() -> object:
        values = [both()]
        while tokens and tokens[0] == "||":
            tokens.pop(0)
            values.append(both())
        if len(values) == 1:
            return values[0]
        if any(values):
            return True
        return None if None in values else False

    try:
        value = either()
    except IndexError:
        return None
    if tokens or value is None:
        return None
    return bool(value)


# --- the event, branch and path filters -----------------------------------------------------


def _glob(pattern: str) -> re.Pattern[str] | None:
    """A GitHub filter pattern; None when it uses a form not read here."""
    if any(character in pattern for character in "[]{}+"):
        return None
    out, index = "", 0
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out, index = out + "(?:.*/)?", index + 3
        elif pattern.startswith("**", index):
            out, index = out + ".*", index + 2
        elif pattern[index] == "*":
            out, index = out + "[^/]*", index + 1
        elif pattern[index] == "?":
            # GitHub's "?" repeats the character before it, which is not read here.
            return None
        else:
            out, index = out + re.escape(pattern[index]), index + 1
    return re.compile(out + r"\Z")


def _matches(value: str | None, patterns: object) -> bool | None:
    """Whether the ordered patterns take the value; a later ``!`` pattern takes it back."""
    if value is None or not isinstance(patterns, list) or not patterns:
        return None
    taken = False
    for pattern in patterns:
        if not isinstance(pattern, str):
            return None
        compiled = _glob(pattern.removeprefix("!"))
        if compiled is None:
            return None
        if compiled.match(value):
            taken = not pattern.startswith("!")
    return taken


def _event_filter(
    event: str,
    filters: object,
    base_branch: str | None,
    head_branch: str | None,
    changed: Sequence[str],
) -> bool | None:
    """A PR filters the base branch. A push filters the branch carrying the change."""
    if filters is None:
        return True
    if not isinstance(filters, dict):
        return None
    branch = base_branch
    if event == "push":
        branch = head_branch
        if not ("branches" in filters or "branches-ignore" in filters) and (
            "tags" in filters or "tags-ignore" in filters
        ):
            return False  # tags only
        if branch is None and base_branch and filters.get("branches") == [base_branch]:
            return False  # a push to the landing branch itself
    answers: list[bool | None] = []
    types = filters.get("types")
    if types is not None:
        types = [types] if isinstance(types, str) else types
        if not isinstance(types, list) or not all(isinstance(t, str) for t in types):
            return None
        answers.append(bool(_READY_TYPES.intersection(types)))
    if "branches" in filters:
        answers.append(_matches(branch, filters["branches"]))
    if "branches-ignore" in filters:
        ignored = _matches(branch, filters["branches-ignore"])
        answers.append(None if ignored is None else not ignored)
    for key, wanted in (("paths", True), ("paths-ignore", False)):
        if key not in filters:
            continue
        found = [_matches(path, filters[key]) for path in changed]
        if None in found:
            answers.append(None)
        elif wanted:
            answers.append(any(found))
        else:
            answers.append(not all(found))
    if False in answers:
        return False
    return None if None in answers else True


def _events(
    on: object, base: str | None, head: str | None, changed: Sequence[str]
) -> dict[str, bool | None]:
    """Keep the trigger and each subsequent condition on the same event until the step."""
    if isinstance(on, str):
        on = [on]
    if isinstance(on, list) and all(isinstance(event, str) for event in on):
        on = dict.fromkeys(on)
    if not isinstance(on, dict) or not on:
        return {_PR_EVENT: None}
    return {
        event: _event_filter(event, on[event], base, head, changed)
        for event in (_PR_EVENT, "pull_request_target", "push")
        if event in on
    }


def _when(
    events: dict[str, bool | None], expression: object, base: str | None
) -> dict[str, bool | None]:
    return {
        event: _all(active, condition(expression, base, event))
        for event, active in events.items()
    }


def _applies(events: dict[str, bool | None]) -> bool | None:
    if any(events.values()):
        return True
    return None if None in events.values() else False


# --- the command lines ----------------------------------------------------------------------


def _script_lines(script: str) -> Iterator[str]:
    held = ""
    for line in script.splitlines():
        stripped = line.strip()
        if not held and stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            held += stripped[:-1].rstrip() + " "
            continue
        yield held + stripped
        held = ""
    if held:
        yield held


def _test_words(words: list[str]) -> list[str] | None:
    """Return arguments only for launchers we can read. Discovery is independent of this."""
    for index, word in enumerate(words):
        before = words[index - 1] if index else ""
        if before in _PREFIX_VALUED:
            continue
        if word == "pytest" or word.endswith("/pytest"):
            return words[index + 1 :]
        if not (
            word in _PREFIXES
            or word in _PREFIX_FLAGS
            or word in _PREFIX_VALUED
            or (before == "timeout" and word.startswith("--kill-after="))
            or (
                (before == "timeout" or before.startswith("--kill-after="))
                and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[smhd]?", word)
            )
            or _ASSIGNMENT.match(word)
        ):
            return None
    return None


def _opaque_pytest(words: list[str]) -> bool:
    """An unfamiliar launcher can still name a test. Ignore data and package installation."""
    if not words or Path(words[0]).name in {"echo", "printf", "grep", "rg", "cat"}:
        return False
    if "install" in words and "pip" in words:
        return False
    # An expression in command position may expand to the entire test invocation.
    if words[0].startswith("${{") or re.fullmatch(
        r"\$\{?(?:\w+_)?(?:PYTEST|TESTS?|COMMAND|CMD)\}?", words[0], re.IGNORECASE
    ):
        return True
    return any(
        _PYTEST_WORD.search(word)
        for i, word in enumerate(words)
        if not (i and words[i - 1] in _PREFIX_VALUED) and not _ASSIGNMENT.match(word)
    )


def _local_file(root: Path, name: str, seen: frozenset[Path]) -> Path | None:
    """Follow only references inside this checkout, and stop recursive calls."""
    try:
        path = (root / name).resolve()
        if path in seen or not path.is_relative_to(root.resolve()):
            return None
        return path if path.is_file() else None
    except (OSError, ValueError, RuntimeError):
        return None


def _shell_source(words: list[str]) -> str | None:
    """A shell script executed directly or given to a shell, without executing it here."""
    while words and _ASSIGNMENT.match(words[0]):
        words = words[1:]
    if not words:
        return None
    if Path(words[0]).name in _SHELLS:
        for word in words[1:]:
            if not word.startswith("-"):
                return word
            if not word.startswith("--") and "c" in word:
                return None  # an inline command, not a file
    return words[0] if words[0].endswith((".sh", ".bash")) else None


def pytest_calls(
    script: str, root: Path | None = None, seen: frozenset[Path] = frozenset()
) -> Iterator[tuple[str, list[str] | None]]:
    """Each ``pytest`` call of a ``run`` script: its text and its arguments.

    The arguments are None when the call cannot be read, or runs from a directory the script
    changed to.
    """
    moved = False
    for line in _script_lines(script):
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            words = list(lexer)
        except ValueError:
            if _PYTEST_WORD.search(line):
                yield line, None
            continue
        segment: list[str] = []
        for word in [*words, ";"]:
            if word not in _SEPARATORS:
                segment.append(word)
                continue
            arguments = _test_words(segment)
            if segment and segment[0] in {"cd", "pushd", "popd"}:
                moved = True
            source = _shell_source(segment)
            if source is not None:
                path = _local_file(root, source, seen) if root and not moved else None
                try:
                    text = path.read_text(encoding="utf-8") if path else None
                except (OSError, ValueError):
                    text = None
                if text is None or path is None:
                    yield shlex.join(segment), None
                else:
                    yield from pytest_calls(text, root, seen | {path})
            elif arguments is None:
                if _opaque_pytest(segment):
                    yield line if segment == words else shlex.join(segment), None
            elif "--collect-only" not in arguments:
                cut = next(
                    (i for i, a in enumerate(arguments) if a[:1] in "<>" and a), None
                )
                if cut is not None:
                    # "2>&1" leaves its descriptor number before the operator.
                    cut -= 1 if cut and arguments[cut - 1].isdigit() else 0
                    segment = segment[: len(segment) - len(arguments) + cut]
                    arguments = arguments[:cut]
                yield shlex.join(segment), None if moved else arguments
            segment = []


def _targets(root: Path, arguments: Sequence[str]) -> list[str] | None:
    """The tests a call names, folders and globs expanded; None when they cannot be told."""
    found: list[str] = []
    value_next = False
    for word in arguments:
        if value_next:
            value_next = False
            continue
        if "$" in word:
            return None
        if word.startswith("-"):
            value_next = word in _VALUED
            continue
        path, selector, case = word.partition("::")
        if not path or Path(path).is_absolute() or ".." in Path(path).parts:
            return None
        matched = sorted(root.glob(path)) if "*" in path else [root / path]
        if not matched:
            return None
        for target in matched:
            if not target.resolve().is_relative_to(root.resolve()):
                return None
            if target.is_dir():
                files = sorted(
                    p.relative_to(root).as_posix()
                    for p in target.rglob("*.py")
                    if is_test_file(p.name)
                )
                if not files:
                    return None
                found += files
            elif target.is_file():
                found.append(f"{target.relative_to(root).as_posix()}{selector}{case}")
            else:
                return None
    # A call that names no test runs the configured test paths, which are not told apart here.
    return found or None


# --- the whole answer -----------------------------------------------------------------------


def _workflow_commands(
    root: Path,
    path: Path,
    events: dict[str, bool | None],
    base_branch: str | None,
    head: str,
    held: set[str],
    seen: frozenset[Path],
    document: dict[object, object],
    caller: str = "",
) -> Iterator[ModelRsdHostedCommand]:
    name = path.name

    def unread(job: str, why: str, command: str = "") -> ModelRsdHostedCommand:
        return ModelRsdHostedCommand(
            workflow=name,
            job=job,
            command=command,
            state=EnumHostedCommandState.OWED,
            why=why,
        )

    def read_steps(
        steps: object,
        label: str,
        active: dict[str, bool | None],
        moved: bool,
        visited: frozenset[Path],
    ) -> Iterator[ModelRsdHostedCommand]:
        if not isinstance(steps, list) or not steps:
            yield unread(label, "no readable steps")
            return
        for number, step in enumerate(steps, 1):
            if not isinstance(step, dict):
                yield unread(label, f"step {number} cannot be read")
                continue
            step_events = _when(active, step.get("if"), base_branch)
            applies_here = _applies(step_events)
            elsewhere = moved or bool(step.get("working-directory"))
            action = step.get("uses")
            if isinstance(action, str):
                if not action.startswith("./"):
                    continue
                path = _local_file(
                    root, f"{action}/action.yml", visited
                ) or _local_file(root, f"{action}/action.yaml", visited)
                document = _load(path) if path else None
                runs = document.get("runs") if isinstance(document, dict) else None
                if (
                    path is None
                    or not isinstance(runs, dict)
                    or runs.get("using") != "composite"
                ):
                    if applies_here is not False:
                        yield unread(label, "local action cannot be read", action)
                    continue
                yield from read_steps(
                    runs.get("steps"), label, step_events, elsewhere, visited | {path}
                )
                continue
            script = step.get("run")
            if not isinstance(script, str) or not script.strip():
                yield unread(label, f"step {number} cannot be read")
                continue
            for command, arguments in pytest_calls(script, None if elsewhere else root):
                state, why = _decide(
                    root, None if elsewhere else arguments, applies_here, head, held
                )
                yield ModelRsdHostedCommand(
                    workflow=name, job=label, command=command, state=state, why=why
                )

    jobs = document.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        yield unread(caller, "the workflow has no readable jobs")
        return
    for key, job in jobs.items():
        label = f"{caller}/{key}" if caller else str(key)
        if not isinstance(job, dict):
            yield unread(label, "the job cannot be read")
            continue
        job_events = _when(events, job.get("if"), base_branch)
        uses = job.get("uses")
        if isinstance(uses, str):
            called = _local_file(root, uses, seen) if uses.startswith("./") else None
            if called is None:
                if _applies(job_events) is not False:
                    yield unread(label, "the called workflow is not in this tree", uses)
                continue
            inner = _load(called)
            if isinstance(inner, str):
                yield unread(label, inner, uses)
                continue
            yield from _workflow_commands(
                root,
                called,
                job_events,
                base_branch,
                head,
                held,
                seen | {called},
                inner,
                label,
            )
            continue
        moved = _working_directory(document) or _working_directory(job)
        yield from read_steps(job.get("steps"), label, job_events, moved, seen)


def _working_directory(holder: dict[object, object]) -> bool:
    defaults = holder.get("defaults")
    run = defaults.get("run") if isinstance(defaults, dict) else None
    return isinstance(run, dict) and bool(run.get("working-directory"))


def _all(left: bool | None, right: bool | None) -> bool | None:
    if left is False or right is False:
        return False
    return None if left is None or right is None else True


def _decide(
    root: Path,
    arguments: list[str] | None,
    applies: bool | None,
    head: str,
    held: set[str],
) -> tuple[EnumHostedCommandState, str]:
    if applies is False:
        return EnumHostedCommandState.NOT_FOR_CHANGE, "a condition is false"
    if applies is None:
        return EnumHostedCommandState.OWED, "a condition cannot be read"
    try:
        targets = None if arguments is None else _targets(root, arguments)
    except (OSError, ValueError, NotImplementedError):
        targets = None
    if targets is None:
        return EnumHostedCommandState.OWED, "the tests it names cannot be told"
    missed = [t for t in targets if t not in held and t.partition("::")[0] not in held]
    if missed:
        return EnumHostedCommandState.OWED, f"not run at {head[:12]}"
    return EnumHostedCommandState.RAN, f"run at {head[:12]}"


def _load(path: Path) -> dict[object, object] | str:
    """The workflow document, or why it was not read."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return f"not read: {type(exc).__name__}"
    if not isinstance(document, dict):
        return "not read: not a mapping"
    return document


def hosted_commands(
    root: Path,
    *,
    changed: Sequence[str],
    base_branch: str,
    head: str,
    runs: Sequence[ModelRsdRanTests],
    head_branch: str | None = None,
) -> tuple[ModelRsdHostedCommand, ...]:
    """Every hosted test command of the tree, decided for this change at this head."""
    folder = root / WORKFLOWS
    # A revision is enough to compute a merge base, but cannot disprove a branch filter.
    base = (
        base_branch.removeprefix("refs/remotes/")
        .removeprefix("origin/")
        .removeprefix("refs/heads/")
    )
    branch = None if not base or re.fullmatch(r"[0-9a-fA-F]{7,64}", base) else base
    held = {s for run in runs if run.head == head for s in run.selectors}
    try:
        paths = sorted(p for p in folder.iterdir() if p.suffix in (".yml", ".yaml"))
    except FileNotFoundError:
        return ()
    except OSError as exc:
        return (
            ModelRsdHostedCommand(
                workflow=WORKFLOWS.as_posix(),
                state=EnumHostedCommandState.OWED,
                why=f"not read: {type(exc).__name__}",
            ),
        )
    found: list[ModelRsdHostedCommand] = []
    for path in paths:
        try:
            document = _load(path)
            if isinstance(document, str):
                found.append(
                    ModelRsdHostedCommand(
                        workflow=path.name,
                        state=EnumHostedCommandState.OWED,
                        why=document,
                    )
                )
                continue
            # YAML 1.1 reads the key ``on`` as true.
            on = document.get("on", document.get(True))
            if isinstance(on, dict) and set(on) == {"workflow_call"}:
                continue  # read where a job of this tree calls it
            found += _workflow_commands(
                root,
                path,
                _events(on, branch, head_branch, changed),
                branch,
                head,
                held,
                frozenset({path}),
                document,
            )
        except Exception as exc:  # a shape not foreseen is owed, never absent
            found.append(
                ModelRsdHostedCommand(
                    workflow=path.name,
                    state=EnumHostedCommandState.OWED,
                    why=f"not read: {type(exc).__name__}",
                )
            )
    return tuple(dict.fromkeys(found))


def owed_names(commands: Sequence[ModelRsdHostedCommand]) -> list[str]:
    """Each owed command as the verdict line names it: the command or the file, then its job.

    The job stands behind: a job key that ends in "token" before a colon reads as a secret.
    """
    return list(
        dict.fromkeys(
            f"{c.command} ({c.job})" if c.command else f"{c.workflow} ({c.why})"
            for c in commands
            if c.state is EnumHostedCommandState.OWED
        )
    )


def _executed(files: Sequence[str], xml: str) -> tuple[str, ...]:
    """Credit only selectors with test results, never collection errors or skipped cases.

    Index the report once. One passing module in a shard says nothing about its neighbours.
    """
    if not xml:
        return ()
    modules = {
        f.removesuffix(".py").replace("/", "."): f for f in files if "::" not in f
    }
    by_file: dict[str, list[ET.Element]] = {}
    for case in ET.fromstring(xml).iter("testcase"):
        module = case.get("classname") or case.get("name") or ""
        while module and module not in modules:
            module = module.rpartition(".")[0]
        if module:
            by_file.setdefault(modules[module], []).append(case)
    executed = []
    for entry in files:
        cases = junit_cases(xml, entry) if "::" in entry else by_file.get(entry, [])
        if cases and all(
            c.find("error") is None and c.find("skipped") is None for c in cases
        ):
            executed.append(entry)
    return tuple(executed)


class ChangeRuns:
    """The hooks, commands and tests of one change."""

    def __init__(self) -> None:
        # The selectors with execution evidence, keyed by the run's requested selectors.
        self.whole: dict[tuple[str, ...], tuple[str, ...]] = {}

    def _new(self, parts: ChangeParts, head: str, base: str) -> tuple[str, ...]:
        trees = (
            str(parts.runner.root),
            str(parts.scratch / "base"),
            str(parts.scratch / "staged"),
        )
        return new_findings(head, base, trees)

    def _excused(
        self, parts: ChangeParts, item: str, output: str, on_base: str
    ) -> list[Red]:
        new = self._new(parts, output, on_base)
        if not new:
            parts.notes.append(f"{item}: red on the base too, not this change's")
            return []
        return [Red(item, "\n".join(new[: parts.runner.tail_lines]))]

    @staticmethod
    def _base_env(parts: ChangeParts, item: str) -> dict[str, str]:
        """The base tree's own packages before the job's installation, proven by an import."""
        shadowed = parts.shadowed_in(parts.base_tree)
        if shadowed is not None:
            raise CannotCheckError(
                f"{item}: the run on the merge base did not complete: {shadowed}"
            )
        return parts.control_env(parts.base_tree)

    def hook(self, parts: ChangeParts, hook_id: str) -> list[Red]:
        """One hook of the repository's own configuration that no commit runs and CI does."""
        code, output = self._run_hook(parts, hook_id, parts.staged_tree, parts.env)
        if code == 0:
            return []
        if "No hook with id" in output:
            raise CannotCheckError(
                f"hook {hook_id} is required and not in this change's configuration"
            )
        if "- hook id:" not in output:
            raise CannotCheckError(
                f"hook {hook_id} did not run: {parts.runner.tail(output)}"
            )
        with parts.lock:
            env = self._base_env(parts, hook_id)
            base_code, on_base = self._run_hook(
                parts, hook_id, parts.base_tree, env, "--all-files"
            )
            parts.runner.git("reset", "-q", "--hard", cwd=parts.base_tree)
            parts.runner.git("clean", "-qfd", cwd=parts.base_tree)
        red = [Red(hook_id, parts.runner.tail(output))]
        if base_code == 0 or "No hook with id" in on_base:
            return red
        if base_code != 1 or "- hook id:" not in on_base:
            raise CannotCheckError(
                f"hook {hook_id}: the run on the merge base did not complete "
                f"(exit {base_code}): {parts.runner.tail(on_base)}"
            )
        return self._excused(parts, hook_id, output, on_base)

    @staticmethod
    def _run_hook(
        parts: ChangeParts,
        hook_id: str,
        tree: Path,
        env: Mapping[str, str],
        *extra: str,
    ) -> tuple[int, str]:
        """The hook at the configured stage, or at the commit stage when it runs only there."""
        code, output = 0, ""
        for stage in (parts.checks.hook_stage, "pre-commit"):
            code, output = parts.runner.run(
                [
                    parts.python,
                    "-m",
                    "pre_commit",
                    "run",
                    hook_id,
                    "--hook-stage",
                    stage,
                    "--color",
                    "never",
                    *extra,
                ],
                f"hook {hook_id}",
                cwd=tree,
                env=env,
            )
            if "No hook with id" not in output:
                break
        return code, output

    def command(self, parts: ChangeParts, name: str, argv: Sequence[str]) -> list[Red]:
        """One check CI runs as a command of its own; ``{python}`` and ``{base}`` are filled in."""
        filled = [a.format(python=parts.python, base=parts.base) for a in argv]
        code, output = parts.runner.run(filled, name, env=parts.env)
        if code == 0:
            return []
        if code != 1:
            raise CannotCheckError(f"{name} exited {code}: {parts.runner.tail(output)}")
        with parts.lock:
            env = self._base_env(parts, name)
            base_code, on_base = parts.runner.run(
                filled, name, cwd=parts.base_tree, env=env
            )
        if base_code == 0:
            new = self._new(parts, output, on_base)[: parts.runner.tail_lines]
            return [Red(name, "\n".join(new) or parts.runner.tail(output))]
        if base_code != 1 or any(word in on_base for word in _CRASHED):
            raise CannotCheckError(
                f"{name}: the run on the merge base did not complete "
                f"(exit {base_code}): {parts.runner.tail(on_base)}"
            )
        return self._excused(parts, name, output, on_base)

    def tests(
        self,
        parts: ChangeParts,
        files: Sequence[str],
        required: Sequence[str] = (),
    ) -> list[Red]:
        """The given selectors in one process. Each ``required`` one must have run a test."""
        code, output, xml, short = self._pytest(
            parts, files, parts.runner.root, parts.env
        )
        if not short and code in (0, 1) and not _DESELECTED.search(output):
            self.whole[tuple(files)] = _executed(files, xml)
        failed = list(dict.fromkeys(_FAILED_TEST.findall(output)))
        silent = [
            entry
            for entry in (required or ())
            if not any(map(_ran, _cases(xml, entry)))
        ]
        if not failed:
            ran = any(map(_ran, ET.fromstring(xml).iter("testcase"))) if xml else False
            if code == 0 and ran and not silent and not short:
                return []
            if short and code in _COMPARABLE:
                raise CannotCheckError(f"pytest exited {code}: {short}")
            raise CannotCheckError(
                f"pytest exited {code} and ran no test of {', '.join(silent or files)}"
                if code in (0, 5)
                else f"pytest exited {code} and named no failing test: "
                f"{parts.runner.tail(output)}"
            )
        reds, open_ = self._against_base(
            parts, files, failed, xml, bool(short) or code not in _COMPARABLE
        )
        if short or code not in _COMPARABLE:
            open_.append(f"pytest exited {code}: {short or 'the run did not finish'}")
        if silent:
            open_.append(f"ran no test of {', '.join(silent)}")
        if open_:
            raise PartlyDoneError("; ".join(open_), reds)
        return reds

    def _against_base(
        self,
        parts: ChangeParts,
        files: Sequence[str],
        failed: list[str],
        xml: str,
        head_short: bool,
    ) -> tuple[list[Red], list[str]]:
        """The reds that are this change's, and what of the comparison did not complete."""
        with parts.lock:
            tree = parts.base_tree
            red_files = {test.split("::")[0] for test in failed}
            there = [
                asked
                for asked in files
                if (file := asked.split("::")[0]) in red_files
                and (tree / file).is_file()
            ]
            known = {asked.split("::")[0] for asked in there}
            why, on_base, base_xml = "", "", ""
            if there:
                try:
                    why, on_base, base_xml = self._base_tests(parts, there)
                except CannotCheckError as exc:
                    why = str(exc)
        base_failed = set(_FAILED_TEST.findall(on_base))
        reds: list[Red] = []
        unconfirmed: list[str] = []
        unlike: dict[str, tuple[FailureRead, FailureRead]] = {}
        for test in failed:
            file = test.split("::")[0]
            if file not in known:
                reds.append(Red(test, self._own_text(parts, xml, test)))
            elif why:
                unconfirmed.append(f"{test}: {why}")
            elif file in base_failed:
                unconfirmed.append(f"{test}: the merge base could not collect {file}")
            elif test not in base_failed:
                reds.append(Red(test, self._own_text(parts, xml, test)))
            elif "::" not in test:
                unconfirmed.append(f"{test}: could not be collected on either tree")
            else:
                here, there_ = (
                    self._read_failure(parts, report, test)
                    for report in (xml, base_xml)
                )
                found = judge_same_red(here, there_)
                if here is None or there_ is None or found is EnumSameRed.UNKNOWN:
                    unconfirmed.append(f"{test}: its failure text was not read")
                elif found is EnumSameRed.RERUN:
                    unlike[test] = (here, there_)
                elif found is EnumSameRed.NEW:
                    reds.append(self._other_red(parts, xml, test))
                elif head_short:
                    unconfirmed.append(f"{test}: the head's run did not finish")
                else:
                    parts.notes.append(
                        f"{test}: red on the base too, not this change's"
                    )
        by_run, not_read = self._by_the_run(parts, files, there, unlike)
        unconfirmed += not_read
        for test, found in by_run.items():
            if found is EnumSameRed.NEW:
                reds.append(self._other_red(parts, xml, test))
            elif head_short:
                unconfirmed.append(f"{test}: the head's run did not finish")
            else:
                parts.notes.append(f"{test}: red on the base too, not this change's")
        return reds, unconfirmed

    def _other_red(self, parts: ChangeParts, xml: str, test: str) -> Red:
        return Red(
            test,
            "fails here on another assertion than on the merge base\n"
            + self._own_text(parts, xml, test),
        )

    def _by_the_run(
        self,
        parts: ChangeParts,
        files: Sequence[str],
        there: Sequence[str],
        unlike: Mapping[str, tuple[FailureRead, FailureRead]],
    ) -> tuple[dict[str, EnumSameRed], list[str]]:
        """The reds whose two texts differ, judged with a second run of each tree.

        Returns the ones judged same or new, and what of the others did not complete.
        """
        if not unlike:
            return {}, []
        judged: dict[str, EnumSameRed] = {}
        not_read: list[str] = []
        # A second run that raises settles nothing and must lose no red that needed none.
        try:
            asked_files = {test.split("::")[0] for test in unlike}
            code, _, head_again, short = self._pytest(
                parts,
                [s for s in files if s.split("::")[0] in asked_files],
                parts.runner.root,
                parts.env,
            )
            if short or code not in _COMPARABLE:
                head_again = ""
            with parts.lock:
                why, _, base_again = self._base_tests(
                    parts, [s for s in there if s.split("::")[0] in asked_files]
                )
            for test, (here, there_) in unlike.items():
                again = [
                    self._read_failure(parts, report, test)
                    for report in (head_again, base_again)
                ]
                found = judge_same_red(here, there_, *again, repeated=True)
                if found in (EnumSameRed.SAME, EnumSameRed.NEW):
                    judged[test] = found
                else:
                    said = why or "its failure text was not read a second time"
                    not_read.append(f"{test}: {said}")
        except Exception as exc:
            said = (
                str(exc)
                if isinstance(exc, CannotCheckError)
                else f"a checker raised {type(exc).__name__}: {exc}"
            )
            return {}, [f"{test}: {said}" for test in unlike]
        return judged, not_read

    def _base_tests(
        self, parts: ChangeParts, selectors: list[str]
    ) -> tuple[str, str, str]:
        """Why the base run did not complete ("" when it did), its output and its report."""
        env = self._base_env(parts, "tests")
        code, output, xml, short = self._pytest(parts, selectors, parts.base_tree, env)
        missing = _NOT_FOUND.findall(output)
        if missing:
            # A test the base does not have is "not there": ask again for the others.
            selectors = [
                s for s in selectors if not any(m.endswith(s) for m in missing)
            ]
            if not selectors:
                return "", "", ""
            code, output, xml, short = self._pytest(
                parts, selectors, parts.base_tree, env
            )
        if code not in _COMPARABLE or short:
            why = f"the tests of the merge base did not complete (exit {code})"
            return f"{why}: {short}" if short else why, "", ""
        return "", output, xml

    @staticmethod
    def _read_failure(
        parts: ChangeParts, junit_xml: str, test_id: str
    ) -> FailureRead | None:
        """What one failing test raised, where, and said; None when any of it is missing."""
        cases = junit_cases(junit_xml, test_id) if junit_xml else []
        said = [
            problem.get("message") or ""
            for case in cases
            for problem in case
            if problem.tag in ("failure", "error")
        ]
        recorded = [
            (prop.get("name"), prop.get("value") or "")
            for case in cases
            for prop in case.iter("property")
        ]
        raised = [value for name, value in recorded if name == _RAISED_PROPERTY]
        if not raised or not any(text.strip() for text in said):
            return None
        causes = [value for name, value in recorded if name == _CAUSES_PROPERTY]
        place, message = "\n".join(raised), "\n".join(said + causes)
        for tree in (parts.scratch / "base", parts.runner.root):
            place = place.replace(str(tree), "<tree>")
            message = message.replace(str(tree), "<tree>")
        return FailureRead(place, message)

    @staticmethod
    def _own_text(parts: ChangeParts, junit_xml: str, test_id: str) -> str:
        """The end of this test's own failure; never the text of the run or of another test."""
        texts = [
            problem.text or problem.get("message") or ""
            for case in (junit_cases(junit_xml, test_id) if junit_xml else ())
            for problem in case
            if problem.tag in ("failure", "error")
        ]
        if not texts:
            return f"the run of {test_id} ended in an error; it has no text of its own"
        return parts.runner.tail("\n".join(texts))

    @staticmethod
    def _pytest(
        parts: ChangeParts, tests: Sequence[str], tree: Path, env: Mapping[str, str]
    ) -> tuple[int, str, str, str]:
        """One run's exit code, output and report, and how it fell short of its tests."""
        report = parts.scratch / f"tests-{uuid4().hex}.xml"
        plugins = parts.scratch / f"run-{uuid4().hex}"
        plugins.mkdir()
        plugin = Path(__file__).parents[1] / "services" / "run_facts_plugin.py"
        (plugins / f"{_RUN_PLUGIN}.py").write_bytes(plugin.read_bytes())
        record = plugins / COUNT_FILE
        path = os.pathsep.join(filter(None, (str(plugins), env.get("PYTHONPATH"))))
        code, output = parts.runner.run(
            [
                parts.python,
                "-m",
                "pytest",
                *tests,
                "-q",
                "-p",
                "no:cacheprovider",
                "-p",
                _RUN_PLUGIN,
                *parts.checks.pytest_args,
                # One file that cannot be imported must not keep every other test from running.
                "--continue-on-collection-errors",
                # A value the runner cuts out of a message cannot be compared.
                "-o",
                "verbosity_assertions=2",
                f"--junitxml={report}",
            ],
            "tests",
            cwd=tree,
            env={**env, "PYTHONPATH": path},
        )
        xml = report.read_text(encoding="utf-8") if report.is_file() else ""
        if not record.is_file():
            return code, output, xml, "the run recorded no count of its tests"
        count = json.loads(record.read_text(encoding="utf-8"))
        short = ""
        if count["finished"] < count["collected"]:
            short = (
                f"{count['finished']} of {count['collected']} collected tests "
                "have a result"
            )
        return code, output, xml, short


class _UnreadListError(Exception):
    """The list the job was given could not be read, so nothing is judged."""


class _ReadNotDoneError(_UnreadListError):
    """A read the list needs did not complete: CANNOT-CHECK, not only a note."""


def _fact_gate_command(root: Path, base: str) -> list[str] | None:
    """The deployment-fact gate's own command against one base; None where there is no gate.

    The base is the merge base the check already computed, never the base ref's tip: a
    gate that compared with the tip would judge commits the change never made.
    """
    if not (root / _FACT_GATE_ENTRY).is_file():
        return None
    return [
        "env",
        f"PYTHONPATH={root / 'src'}",
        sys.executable,
        "-m",
        _FACT_GATE_MODULE,
        "--base",
        base,
        "--repo-root",
        str(root),
    ]


def _unimported_command(root: Path) -> list[str] | None:
    """The CI script for handlers nothing imports; None where the repository has no script."""
    script = root / _UNIMPORTED_SCRIPT
    if not script.is_file():
        return None
    return [sys.executable, str(script)]


def _read_boundary_examples(
    root: Path, named: str
) -> tuple[ModelRsdBoundaryExample, ...]:
    """The examples the caller's file holds; an unreadable file ends the check, never guesses."""
    if not named:
        return ()
    path = Path(named)
    if not path.is_absolute():
        path = root / path
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CannotCheckError(
            f"the boundary examples file was not read: {type(exc).__name__}: {exc}"
        ) from exc
    try:
        document = json.loads(text)
        if not isinstance(document, list):
            raise ValueError("the file does not hold a JSON list")
        return tuple(ModelRsdBoundaryExample.model_validate(item) for item in document)
    except (ValueError, ValidationError, TypeError) as exc:
        raise CannotCheckError(
            f"the boundary examples file was not read: {exc}"
        ) from exc


def _own_bytes(environment: Path, ceiling: int) -> int:
    """Disk blocks of the regular files with exactly one link under one environment.

    One walker; it stops as soon as the ceiling is passed, because the answer above the
    ceiling is already refused and the rest of the tree needs no reading.
    """

    def refused(exc: OSError) -> None:
        # A folder that was not read would be counted as owning nothing.
        raise CannotCheckError(f"the environment's own bytes were not read: {exc}")

    total = 0
    for folder, _dirs, files in os.walk(environment, onerror=refused):
        for name in files:
            try:
                info = os.lstat(Path(folder) / name)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                total += info.st_blocks * 512
                if total > ceiling:
                    return total
    return total


def _criteria_without_example(
    delivered: Sequence[str], examples: Sequence[ModelRsdBoundaryExample]
) -> tuple[str, ...]:
    """Return delivered labels not named by any complete boundary example."""
    named = {
        _spell(example.criterion)
        for example in examples
        if example.criterion.strip()
        and example.caller.strip()
        and example.input.strip()
        and example.observed_answer.strip()
    }
    return tuple(label for label in delivered if _spell(label) not in named)


def _judge_gate_runs(
    runs: Sequence[tuple[str, int, str]],
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Classify gate runs into reds and could-not-run results, preserving order."""
    reds: list[tuple[str, str]] = []
    could_not: list[str] = []
    for name, code, output in runs:
        if code == 0:
            continue
        if code == 1 and "Traceback (most recent call last)" not in output:
            reds.append((name, output))
        else:
            could_not.append(f"the {name} could not run: exited {code}: {output}")
    return tuple(reds), tuple(could_not)


class HandlerRsdHandoverCheck:
    """Refuse an unpushed or dirty tree, then run the change's checks side by side."""

    def handle(
        self, request: ModelRsdHandoverCheckRequest
    ) -> ModelRsdHandoverCheckResult:
        started = time.monotonic()
        notes: list[str] = []
        verdict, item, why, tail = EnumHandoverVerdict.READY, "", "", ""
        unlisted: list[str] = []
        # Holds the owed list once the tests are chosen; empty means they never were.
        chosen: list[tuple[ModelRsdOwedTest, ...]] = []
        # Holds what the hosted commands are judged from, once the change was read.
        hosted_from: list[_HostedFrom] = []
        try:
            with dispatch_budget(request.time_limit_s) as budget:
                self._check(request, budget, notes, unlisted, chosen, hosted_from)
        except NotReadyError as exc:
            verdict, item, tail = EnumHandoverVerdict.NOT_READY, exc.item, exc.tail
        except CannotCheckError as exc:
            verdict, why = EnumHandoverVerdict.CANNOT_CHECK, str(exc)
        except Exception as exc:  # a checker that raised reached no verdict
            verdict = EnumHandoverVerdict.CANNOT_CHECK
            why = f"a checker raised {type(exc).__name__}: {exc}"
        seconds = time.monotonic() - started
        owed = chosen[0] if chosen else None
        hosted = _hosted(hosted_from[0], notes) if hosted_from else None
        return ModelRsdHandoverCheckResult(
            correlation_id=request.correlation_id,
            verdict=verdict,
            item=item,
            why=" ".join(why.split()),
            tail=tail,
            notes=tuple(notes),
            seconds=round(seconds),
            clause_report=_clause_report(request, seconds),
            owed=owed,
            hosted=hosted,
            line=_last_line(
                verdict, item, " ".join(why.split()), unlisted, owed, hosted or ()
            ),
        )

    def _check(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
        unlisted: list[str],
        chosen: list[tuple[ModelRsdOwedTest, ...]],
        hosted_from: list[_HostedFrom],
    ) -> None:
        root = Path(request.worktree).resolve()
        if not root.is_dir():
            raise CannotCheckError(f"worktree is not a directory: {request.worktree}")
        runner = SplitCommands(root, budget, request.output_tail_lines)
        if runner.git("status", "--porcelain", "--untracked-files=normal"):
            raise CannotCheckError("worktree is not clean; commit and push first")
        contract = f"contracts/{request.ticket}.yaml"
        if not runner.git("branch", "-r", "--contains", "HEAD"):
            # Criteria drift needs no push, so it is named before one is asked for.
            why = "HEAD is on no remote branch; push it first"
            try:
                if _head_contract(root, contract) is not None:
                    base = runner.git("merge-base", request.base, "HEAD")
                    before = _base_contract(request, root, base, contract)
                    self._criteria_drift(request, root, contract, before)
            except CannotCheckError as exc:
                why += f"; also not completed: {exc}"
            raise CannotCheckError(why)
        base = runner.git("merge-base", request.base, "HEAD")
        if _head_contract(root, contract) is None:
            raise CannotCheckError(f"missing contract {contract}")
        before = _base_contract(request, root, base, contract)
        uncompleted: list[str] = []
        # The two late gates (OMN-28852 AC1) are asked first and alone, so neither the time
        # limit nor a contract fault of the checks below keeps them unasked.
        self._late_gates(runner, base, notes, uncompleted)
        # The static checks run next, also alone: they take seconds and name a contract fault
        # whatever the time limit leaves for the rest. The delivers comparison is the first of
        # them, so a contract the change left alone is compared too.
        self._delivers_as_given(
            request, root / contract, contract, notes, unlisted, uncompleted
        )
        self._static_contract_checks(request.ticket, runner, contract, before)
        self._boundary_examples(request, root, contract, notes)
        # An unread ticket is answered last: it hides no red of the other parts. The ticket
        # text is live, so this is read on every run and never taken over from an earlier one.
        unread: CannotCheckError | None = None
        try:
            self._criteria_drift(request, root, contract, before)
        except CannotCheckError as exc:
            unread = exc
            notes.append(f"criteria drift: did not finish: {exc}")
        if request.checks is None:
            name = repository_of(root) or "unresolved (no origin URL)"
            uncompleted.append(
                f"repository {name} has no entry in the hand-over check's settings"
            )
        checks = request.checks or ModelRsdRepositoryChecks()
        notes += [f"not run: {text}" for text in checks.not_run]
        if (root / "uv.lock").is_file():
            code, output = runner.run(
                ["uv", "sync", "-q", "--frozen"], "environment sync"
            )
            if code != 0:
                raise CannotCheckError(
                    f"the environment sync exited {code}: {runner.tail(output)}"
                )
        # The environment's own bytes (OMN-28852 AC3) are judged on the environment the
        # check itself uses, after the sync that fills it.
        self._environment_own_bytes(request, root, notes)
        with tempfile.TemporaryDirectory(prefix="rsd-handover-") as scratch:
            parts = _SelectedFileParts(
                runner, base, checks, Path(scratch).resolve(), notes
            )
            settings = request.model_dump_json(
                exclude={
                    "correlation_id",
                    "time_limit_s",
                    "workers",
                    # The clause report comes after the verdict and passes no part.
                    "arm",
                    "clause_fault_time_limit_s",
                    "clause_faults_per_criterion_max",
                }
            )
            passed = _PassedParts(runner, base, settings, notes)
            run = ChangeRuns()
            try:
                if parts.checks.hooks:
                    _ = parts.staged_tree
                self._run_parts(
                    self._parts(
                        request,
                        runner,
                        parts,
                        base,
                        contract,
                        before,
                        notes,
                        uncompleted,
                        chosen,
                        run,
                        hosted_from,
                    ),
                    request.workers,
                    passed,
                    notes,
                    uncompleted,
                    run,
                )
            finally:
                parts.close()
        if unread is not None:
            raise unread

    def _parts(
        self,
        request: ModelRsdHandoverCheckRequest,
        runner: BoundedCommands,
        parts: ChangeParts,
        base: str,
        contract: str,
        before: str | None,
        notes: list[str],
        uncompleted: list[str],
        chosen: list[tuple[ModelRsdOwedTest, ...]],
        run: ChangeRuns,
        hosted_from: list[_HostedFrom],
    ) -> list[Part]:
        changed = runner.git(
            "diff", "--name-only", "--no-renames", base, "HEAD"
        ).splitlines()
        checks = parts.checks
        plan = plan_tests(
            runner.root,
            changed,
            _declared_tests(checks, changed),
            direct_seconds=(
                request.direct_test_seconds
                if checks.direct_test_seconds is None
                else checks.direct_test_seconds
            ),
            heavy_seconds=request.heavy_test_seconds,
            time_limit_s=request.time_limit_s,
        )
        uncompleted += plan.uncompleted
        if plan.left:
            notes.append(f"test files left to CI: {len(plan.left)}")
            notes.append(f"not run: {len(plan.left)} test files left to CI")
        chosen.append(plan.owed)
        head = runner.git("rev-parse", "HEAD")
        current = runner.git("rev-parse", "--abbrev-ref", "HEAD")
        hosted_from.append(
            _HostedFrom(
                runner.root,
                tuple(changed),
                request.base,
                head,
                run,
                None if current == "HEAD" else current,
            )
        )
        for test in plan.owed:
            took = "unrecorded" if test.seconds is None else f"{test.seconds} s"
            notes.append(f"owed: {test.path} ({took}) not run here")
        found: list[Part] = [
            (name, partial(run.command, parts, name, argv), argv)
            for name, argv in checks.commands.items()
        ]
        # The tests every change runs hold the slowest files, so they take two processes.
        first, second = folder_shards(
            plan.every, recorded_seconds(parts.runner.root, uncompleted)
        )
        groups: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = [
            ("tests of every change, 1", first, ()),
            ("tests of every change, 2", second, ()),
            *(
                (f"declared {entry}", files, (entry,))
                for entry, files in plan.folders.items()
            ),
            ("declared tests", plan.cases, plan.cases),
            ("changed tests", plan.changed, ()),
            ("tests naming a changed file", plan.direct, ()),
        ]
        found += [
            (
                f"{name} ({len(files)})",
                partial(run.tests, parts, tuple(sorted(files)), required),
                (name, *sorted(files)),
            )
            for name, files, required in groups
            if files
        ]
        found += [
            (f"hook {h}", partial(run.hook, parts, h), (h, checks.hook_stage))
            for h in checks.hooks
        ]
        found += [
            (
                f"evidence {item} {value}",
                partial(parts.evidence, item, ordinary_command(value)),
                (item, value),
            )
            for item, value in parts.evidence_tests(contract, before)
        ]
        return found

    @staticmethod
    def _run_parts(
        parts: list[Part],
        workers: int,
        passed: _PassedParts,
        notes: list[str],
        uncompleted: list[str],
        run: ChangeRuns,
    ) -> None:
        """Run every part, then answer once: a confirmed red before what did not complete."""
        reds: list[Red] = []
        todo = [part for part in parts if not passed.holds(part[0], part[2])]
        for name, _, selected in parts:
            if passed.holds(name, selected) and (
                held := passed.executed(name, selected)
            ):
                run.whole[tuple(selected[1:])] = held
        if len(todo) < len(parts):
            notes.append(f"passed before on this tree: {len(parts) - len(todo)} parts")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for (name, _, selected), future in [
                (p, pool.submit(_timed, p)) for p in todo
            ]:
                try:
                    found, seconds = future.result()
                except Exception as exc:  # a part that raised completed nothing
                    if isinstance(exc, PartlyDoneError):
                        reds += exc.reds
                    said = (
                        str(exc)
                        if isinstance(exc, CannotCheckError)
                        else f"a checker raised {type(exc).__name__}: {exc}"
                    )
                    uncompleted.append(f"{name}: {said}")
                    notes.append(f"{name}: did not finish: {said}")
                    continue
                reds += found
                notes.append(f"{name}: {len(found)} red in {seconds:.0f}s")
                if not found:
                    passed.add(name, selected, run.whole.get(tuple(selected[1:]), ()))
        passed.write(notes)
        if reds:
            notes += [f"red: {red.item}" for red in reds]
            notes += [f"not completed: {what}" for what in uncompleted]
            raise NotReadyError(*reds[0])
        if uncompleted:
            raise CannotCheckError("; ".join(uncompleted))

    def _criteria_drift(
        self,
        request: ModelRsdHandoverCheckRequest,
        root: Path,
        rel: str,
        before: str | None,
    ) -> None:
        # ``before`` is the contract at the merge base: the one the change started from.
        try:
            check_criteria_at_head(
                request.ticket,
                (root / rel).read_text(encoding="utf-8"),
                before,
                rel,
                BusTicketReader(
                    bus_lane=request.ticket_bus_lane,
                    timeout_seconds=request.ticket_read_timeout_s,
                ),
            )
        except yaml.YAMLError as exc:
            raise CannotCheckError(f"{rel} is not valid YAML: {exc}") from exc

    def _delivers_as_given(
        self,
        request: ModelRsdHandoverCheckRequest,
        path: Path,
        rel: str,
        notes: list[str],
        unlisted: list[str],
        uncompleted: list[str],
    ) -> None:
        """NOT-READY when a given label is neither delivered nor named in ``delivered_by``.

        A ``delivered_by`` entry is the contract's claim and nothing here reads the change it
        names: the closing gate holds the Done write on it. A label delivered beyond the given
        list is named in a note and never stops. Whatever cannot be judged is a note; a read
        that did not complete is also named in ``uncompleted``.
        """
        try:
            given, claim_pr = _given_list(request, notes)
            document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            delivered = _delivered_labels(request, document)
            lane = request.job_record.lane if request.job_record else ""
            extra = tuple(label for label in delivered if label not in given)
            if extra:
                rows = _ticket_claims(request)
                peers = (
                    ("the CLAIMs of other jobs were not read",)
                    if rows is None
                    else _peer_holders(rows, extra, lane, request.ticket)
                )
                notes.append(
                    f"also delivers {', '.join(extra)}, not given to this job"
                    + (f"; {', '.join(peers)}" if peers else "")
                )
            entries, refused = _delivered_by_claims(document)
            present = _present_repository(request.origin_url)
            own = _own_number(request.own_pull_request or claim_pr, present)
            changes: dict[str, tuple[str, ...]] = {}
            for entry in entries:
                repo, number = _full_change(entry.change)
                label = _spell(entry.label)
                changes[label] = (*changes.get(label, ()), f"{repo}#{number}")
            for label in (label for label in delivered if label in changes):
                named = ", ".join(dict.fromkeys(changes[label]))
                notes.append(
                    f"{label} is in delivers and has delivered_by {named}; delivers counts"
                )
            settled = [label for label in delivered if label in given]
            selves: list[str] = []
            for label in (label for label in given if label not in delivered):
                counting, reason = _judge_elsewhere(
                    changes.get(label, ()), present, own
                )
                if counting:
                    reason = f"delivered_by {', '.join(counting)}"
                if reason:
                    unlisted.append(f"{label} absent from delivers; {reason}")
                    settled.append(label)
                else:
                    selves += [
                        f"{label}: delivered_by {change} names this change's own pull "
                        "request and does not count"
                        for change in changes.get(label, ())
                    ]
        except _UnreadListError as exc:
            notes.append(str(exc))
            if isinstance(exc, _ReadNotDoneError):
                uncompleted.append(str(exc))
            return
        except Exception as exc:  # a reader that raised read nothing
            why = (
                f"authorised list not read: the comparison raised {type(exc).__name__}"
            )
            notes.append(why)
            uncompleted.append(why)
            return
        # The delivered side is cut to the given labels, so no extra one reaches the rule; and
        # no appended label or stated reason excuses a missing one.
        if all(
            found.verdict.value != "contradiction"
            for found in judge_sets(given, tuple(settled), (), None)
        ):
            return
        missing = tuple(label for label in given if label not in settled)
        notes += unlisted
        lines = [
            f"The job was given {','.join(given)} and {rel} delivers "
            f"{','.join(delivered)}. Deliver every given label, or ask the parent lane "
            "to approve another list.",
            f"To name the change that delivers a label, add to a dod_evidence item of {rel}:",
            "    delivered_by:",
        ]
        for label in missing:
            lines += [f"      - label: {label}", "        change: <owner>/<repo>#<n>"]
        raise NotReadyError(
            f"{rel}:delivers-differs:missing={','.join(missing)}",
            "\n".join((*lines, *refused, *selves)),
        )

    def _static_contract_checks(
        self, ticket: str, runner: BoundedCommands, rel: str, before: str | None
    ) -> None:
        text = (runner.root / rel).read_text(encoding="utf-8")
        refusal = contract_prerequisite(ticket, text, base_text=before)
        if refusal is not None:
            if "INVALID_CHECK_VALUE_NOT_A_COMMAND" in refusal:
                raise CannotCheckError(f"refused command: {refusal}")
            unbound = re.search(r"unbound acceptance criteria: (.+)$", refusal)
            item = f"{rel}:unbound:{unbound[1].replace(' ', '')}" if unbound else rel
            raise NotReadyError(item, refusal)
        # The evidence-binds check of CI and pre-commit, asked with the same base text: its
        # ``--judge`` form takes both texts and reads no file.
        code, output, said = _node_command(
            request_text=json.dumps({"head_text": text, "base_text": before}),
            argv=[_BINDS_MODULE, "--judge"],
            label="evidence-binds check",
            time_limit_s=runner.budget.remaining_s(),
        )
        try:
            violations = json.loads(output)["violations"] if code == 0 else None
        except (ValueError, KeyError, TypeError):
            violations = None
        if violations is None:
            raise CannotCheckError(
                f"the evidence-binds check exited {code}: {runner.tail(said or output)}"
            )
        if violations:
            raise NotReadyError(
                f"{rel}:evidence-binds", runner.tail("\n".join(violations))
            )

    def _late_gates(
        self,
        runner: BoundedCommands,
        base: str,
        notes: list[str],
        uncompleted: list[str],
    ) -> None:
        """Ask the two gates nothing else asked (OMN-28852 AC1); each keeps its own name.

        A red of either is NOT-READY with the gate's name and is never hidden by the other
        gate's answer; one that could not run is CANNOT-CHECK with its name. A repository
        that holds no gate or no script says ``not asked`` and is never red for it.
        """
        gates: list[tuple[str, list[str]]] = []
        fact = _fact_gate_command(runner.root, base)
        if fact is None:
            notes.append(
                f"{_FACT_GATE_NAME}: not asked: this repository holds no "
                f"{_FACT_GATE_ENTRY}"
            )
        else:
            gates.append((_FACT_GATE_NAME, fact))
        unimported = _unimported_command(runner.root)
        if unimported is None:
            notes.append(
                f"{_UNIMPORTED_NAME}: not asked: this repository holds no "
                f"{_UNIMPORTED_SCRIPT}"
            )
        else:
            gates.append((_UNIMPORTED_NAME, unimported))
        runs: list[tuple[str, int, str]] = []
        try:
            for name, argv in gates:
                started = time.monotonic()
                code, output = runner.run(argv, f"gate {name}")
                runs.append((name, code, output))
                said = "green" if code == 0 else f"exited {code}"
                notes.append(f"{name}: {said} in {time.monotonic() - started:.1f}s")
        except TimeLimitError:
            reds, _ = _judge_gate_runs(runs)
            if reds:
                notes += [f"red: {name}" for name, _ in reds]
                raise NotReadyError(
                    reds[0][0],
                    "\n".join(runner.tail(tail) for _, tail in reds),
                ) from None
            raise
        reds, _ = _judge_gate_runs(runs)
        # Every red is named in a note, so the second is never hidden behind the first.
        notes += [f"red: {name}" for name, _ in reds]
        if reds:
            raise NotReadyError(
                reds[0][0],
                "\n".join(runner.tail(tail) for _, tail in reds),
            )
        # A gate that could not run ends the check as CANNOT-CHECK, after the other parts.
        # The texts shown stay short: cut each could-not-run output with the tail so
        # that the whole output has been judged.
        uncompleted += [
            f"the {name} could not run: exited {code}: {runner.tail(output)}"
            for name, code, output in runs
            if code != 0
        ]

    def _boundary_examples(
        self,
        request: ModelRsdHandoverCheckRequest,
        root: Path,
        rel: str,
        notes: list[str],
    ) -> None:
        """Name every delivered criterion with no boundary example (OMN-28852 AC2).

        The answer always lists the missing ones, whatever the settings record says; the
        hand-over is refused only when the record of this node says examples are required.
        The examples are the writer's record of what ran: this check reads them and never
        runs one.
        """
        try:
            document = yaml.safe_load((root / rel).read_text(encoding="utf-8")) or {}
            delivered = _delivered_labels(request, document)
        except _UnreadListError as exc:
            if request.boundary_examples_required:
                raise CannotCheckError(f"boundary examples: {exc}") from exc
            notes.append(f"boundary examples: {exc}")
            return
        examples = _read_boundary_examples(root, request.boundary_examples_file)
        missing = _criteria_without_example(delivered, examples)
        if missing:
            notes.append("boundary examples: missing=" + ",".join(missing))
        else:
            notes.append("boundary examples: every delivered criterion has one")
        notes.append(
            "boundary examples: "
            + ("required" if request.boundary_examples_required else "not required")
        )
        notes.append(
            "boundary examples: the writer's record; the check does not run them"
        )
        if missing and request.boundary_examples_required:
            raise NotReadyError(
                f"boundary-examples:missing={','.join(missing)}",
                "A delivered criterion needs one boundary example: the criterion, a real "
                "caller, the input and the observed answer. Write them into the file the "
                f"caller names ({request.boundary_examples_file or 'none was named'}).",
            )

    def _environment_own_bytes(
        self,
        request: ModelRsdHandoverCheckRequest,
        root: Path,
        notes: list[str],
    ) -> None:
        """Judge the environment's own bytes against the record's ceiling (OMN-28852 AC3).

        Own bytes are the disk blocks of the regular files with exactly one link under the
        environment this check uses: a linked environment owns nothing of its own. The
        ceiling comes from the settings record; unset reads as not judged, never as zero.
        """
        ceiling = request.environment_own_bytes_ceiling_bytes
        if ceiling is None:
            notes.append(
                "environment own bytes: not judged: the ceiling is not in the settings "
                "record"
            )
            return
        environment = root / _ENVIRONMENT
        if not environment.is_dir():
            notes.append(
                f"environment own bytes: no environment under {_ENVIRONMENT}: nothing to "
                "judge"
            )
            return
        size = _own_bytes(environment, ceiling)
        notes.append(
            f"environment own bytes: {size} bytes of files with one link "
            f"(ceiling {ceiling})"
        )
        if size > ceiling:
            raise NotReadyError(
                "environment-own-bytes",
                f"the environment under {_ENVIRONMENT} owns {size} bytes of files with "
                f"one link, above the ceiling {ceiling} of the settings record. Link the "
                "packages into one environment instead of copying them.",
            )


def _node_command(
    *, request_text: str, argv: Sequence[str], label: str, time_limit_s: float
) -> tuple[int, str, str]:
    """Another node's own command, one request on standard input, its streams kept apart."""
    try:
        done = subprocess.run(
            [sys.executable, "-m", *argv],
            input=request_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=clamp_to_budget(time_limit_s),
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise TimeLimitError(f"time limit passed during the {label}") from None
    return done.returncode, done.stdout, done.stderr


def _head_contract(root: Path, rel: str) -> str | None:
    """The contract of the clean worktree, a regular UTF-8 file; None when there is none."""
    path = root / rel
    if path.is_symlink() or path.parent.is_symlink():
        raise CannotCheckError(f"{rel} at HEAD was not read: not a regular file")
    try:
        return path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise CannotCheckError(
            f"{rel} at HEAD was not read: {type(exc).__name__}"
        ) from exc


def _recorded(
    request: ModelRsdHandoverCheckRequest, root: Path, commit: str, rel: str
) -> str | None:
    """The contract at one commit; None only from a successful listing that lacks it."""
    asked = ModelRsdRecordedContractRequest(
        repository_path=root, commit=commit, expected_ticket=request.ticket
    )
    code, output, said = _node_command(
        request_text=asked.model_dump_json() + "\n",
        argv=[_RECORDED_READ_MODULE],
        label=f"read of {rel}",
        time_limit_s=request.time_limit_s,
    )
    if code != 0:
        raise CannotCheckError(f"{rel} at the merge base was not read: {said[-300:]}")
    read = ModelRsdRecordedContract.model_validate_json(output)
    if read.unavailable == "no file at the conventional path":
        return None
    if read.unavailable:
        raise CannotCheckError(
            f"{rel} at the merge base was not read: {read.unavailable}"
        )
    return read.text


def _base_contract(
    request: ModelRsdHandoverCheckRequest, root: Path, base: str, rel: str
) -> str | None:
    """The one read of the merge base's contract, shared by every check that needs it."""
    text = _recorded(request, root, base, rel)
    if text is not None:
        try:
            yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise CannotCheckError(
                f"{rel} at the merge base is not valid YAML: {exc}"
            ) from exc
    return text


def _clause_report(
    request: ModelRsdHandoverCheckRequest, spent_s: float
) -> tuple[str, ...]:
    """The clause-fault lines, within what the check's time limit has left.

    It runs after the verdict and returns lines only, so it can change none.
    """
    try:
        reader = BusTicketReader(
            bus_lane=request.ticket_bus_lane,
            timeout_seconds=request.ticket_read_timeout_s,
        )
        return (
            _SelectedFileReading(reader)
            .report(
                ModelClauseFaultRequest(
                    correlation_id=request.correlation_id,
                    ticket=request.ticket,
                    worktree=request.worktree,
                    arm=request.arm,
                    fault_time_limit_s=request.clause_fault_time_limit_s,
                    faults_per_criterion_max=request.clause_faults_per_criterion_max,
                    budget_s=max(0.0, request.time_limit_s - spent_s),
                )
            )
            .lines
        )
    except Exception as exc:  # a report that raised is no reading and no verdict
        return (f"clause-faults: not judged: the report raised {type(exc).__name__}",)


def read_job_rows(
    request: ModelWorkLedgerQueryRequest, *, bus_lane: str, timeout_s: float
) -> tuple[ModelWorkLedgerQueryResult, str]:
    """One work ledger query over the bus, and the broker login this host asked with."""
    # Imported here: a test with this function replaced must not need a bus client.
    from omnimarket.delegated_test_loop.lane_bus import (
        LabRunBusError,
        bound_lane_principal,
    )
    from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import BusQueryCaller

    logins: list[str] = []

    def topics() -> ModelScmTopics:
        # The caller asks for the topics inside its open bus, where the login is bound.
        with contextlib.suppress(LabRunBusError):
            logins.append(bound_lane_principal())
        return work_ledger_query_topics()

    terminal = BusQueryCaller(bus_lane, timeout_s, topics=topics).ask(
        request, request.correlation_id
    )
    body = terminal.payload
    inner = body.get("result")
    if "query" not in body and isinstance(inner, dict):
        body = inner
    if terminal.failed:
        raise LabRunBusError("the query node refused the read")
    return ModelWorkLedgerQueryResult.model_validate(body), next(iter(logins), "")


def _cell(row: str, key: str) -> str | None:
    """The value of one cell of a row, by the shared row parser."""
    return next(
        (c.value for c in parse_ledger_row(row).cells if c.key == key),
        None,
    )


def _is_claim_of(row: str, lane: str, ticket: str) -> bool:
    if f"lane={lane}" not in row or " | CLAIM | " not in row:
        return False
    try:
        parsed = parse_ledger_row(row)
    except (LedgerRowRefusalError, ValueError):
        return False
    return parsed.row_lane == lane and ticket in parsed.tickets


def _order_key(row: ModelWorkLedgerRowRecord) -> tuple[int, int]:
    return ledger_order_key(row.ledger_seq, row.legacy_ordinal)


def _own_claim(
    claims: list[ModelWorkLedgerRowRecord],
) -> ModelWorkLedgerRowRecord:
    """The newest stored CLAIM of the job's lane on the ticket: this run's own."""
    if not claims:
        raise _UnreadListError(
            "authorised list not read: no stored CLAIM of this lane on the ticket"
        )
    if all(c.ledger_seq is not None or c.legacy_ordinal is not None for c in claims):
        return max(claims, key=_order_key)
    newest = max(c.row_ts for c in claims)
    last = [c for c in claims if c.row_ts == newest]
    if len(last) != 1:
        raise _UnreadListError(
            "authorised list not read: the stored CLAIM is ambiguous"
        )
    return last[0]


def _spell(label: str) -> str:
    """A bare label as the closing gate spells it (AC-03a is AC3a); another word as written."""
    word = label.strip()
    if AC_LABEL_RE.match(word) and readable(word):
        return canonical_ac_label(word)
    return word


def _labels_of(cell: str) -> tuple[str, ...]:
    """The labels of a comma list in the closing gate's spelling."""
    words = (word.strip() for word in cell.split(","))
    return tuple(dict.fromkeys(_spell(w) for w in words if w))


def _peer_holders(
    rows: tuple[ModelWorkLedgerRowRecord, ...],
    extra: tuple[str, ...],
    lane: str,
    ticket: str,
) -> tuple[str, ...]:
    """Which other job's CLAIM in the same answer holds each extra label, where one does."""
    holders: dict[str, str] = {}
    for row in rows:
        if " | CLAIM | " not in row.raw_row:
            continue
        try:
            parsed = parse_ledger_row(row.raw_row)
            peer = parsed.row_lane
            if peer == lane or ticket not in parsed.tickets:
                continue
            held = _labels_of(_cell(row.raw_row, "delivers") or "")
        except (LedgerRowRefusalError, ValueError):
            continue  # an unread peer row only leaves the job's name out
        for label in held:
            holders.setdefault(label, peer or "")
    return tuple(
        f"{label} is on the CLAIM of {holders[label]}"
        for label in extra
        if holders.get(label)
    )


def _ticket_claims(
    request: ModelRsdHandoverCheckRequest,
) -> tuple[ModelWorkLedgerRowRecord, ...] | None:
    """Every CLAIM of the ticket, to name who holds an extra label; None when not read."""
    query = ModelWorkLedgerQueryRequest(
        correlation_id=uuid4(),
        query=EnumWorkLedgerQueryKind.ROWS,
        ticket=request.ticket,
        kinds=("CLAIM",),
    )
    try:
        result, _ = read_job_rows(
            query,
            bus_lane=request.ticket_bus_lane,
            timeout_s=clamp_to_budget(request.ticket_read_timeout_s),
        )
    except Exception:  # the holder's name is all this read adds
        return None
    return result.rows if result.status == "ok" and not result.error else None


def _given_list(
    request: ModelRsdHandoverCheckRequest, notes: list[str]
) -> tuple[tuple[str, ...], str]:
    """The list the job was given (the stored CLAIM's, or the parent's last approval of it),
    with the CLAIM's ``pr=`` cell.

    The read asks only for the rows that name the job's lane: a ticket's whole set outgrows one
    answer. A cut-off answer that holds the job's CLAIM still gives the list.
    """
    record = request.job_record
    if record is None or not record.lane:
        raise _UnreadListError("authorised list not read: no lane name")
    lane, ticket = record.lane, request.ticket
    query = ModelWorkLedgerQueryRequest(
        correlation_id=uuid4(),
        query=EnumWorkLedgerQueryKind.ROWS,
        ticket=ticket,
        kinds=("CLAIM", "MSG"),
        term=lane,
    )
    try:
        result, login = read_job_rows(
            query,
            bus_lane=request.ticket_bus_lane,
            timeout_s=clamp_to_budget(request.ticket_read_timeout_s),
        )
    except Exception as exc:
        raise _ReadNotDoneError(
            f"authorised list not read: approvals not read ({type(exc).__name__})"
        ) from exc
    if result.error or result.status != "ok":
        why = result.refusal.code if result.refusal else "the answer was refused"
        raise _ReadNotDoneError(f"authorised list not read: approvals not read ({why})")
    claims = [row for row in result.rows if _is_claim_of(row.raw_row, lane, ticket)]
    if not claims and result.truncated:
        raise _ReadNotDoneError(
            "authorised list not read: the answer was cut off before this job's CLAIM"
        )
    claim = _own_claim(claims)
    cell = _cell(claim.raw_row, "delivers")
    if cell is None or not _labels_of(cell):
        raise _UnreadListError(
            "authorised list not read: the stored CLAIM has no delivers cell"
        )
    approval = _last_approval(claim, result.rows, lane, ticket)
    if approval is None:
        return _labels_of(cell), _cell(claim.raw_row, "pr") or ""
    writer = _cell(approval.raw_row, "principal")
    on_claim_host = not record.host or record.host == _cell(claim.raw_row, "host")
    if writer and on_claim_host and not login:
        raise _ReadNotDoneError(
            "authorised list not read: approval not verifiable, this host's broker "
            "login was not read"
        )
    if not writer or not login or writer == login or not on_claim_host:
        raise _UnreadListError(
            "authorised list not read: approval not verifiable, its writer cannot be "
            "told apart from the job's host"
        )
    notes.append("delivers list taken from the parent lane's last approval")
    return (
        _labels_of(_cell(approval.raw_row, "delivers") or ""),
        _cell(claim.raw_row, "pr") or "",
    )


def _is_approval(row: str, parent: str, lane: str, ticket: str) -> bool:
    if " | MSG | " not in row or "delivers=" not in row:
        return False
    try:
        parsed = parse_ledger_row(row)
    except (LedgerRowRefusalError, ValueError):
        return False
    to = (_cell(row, "to") or "").split(",")
    return (
        bool(_labels_of(_cell(row, "delivers") or ""))
        and _cell(row, "from") == parent
        and lane in (name.strip() for name in to)
        and ticket in parsed.tickets
    )


def _last_approval(
    claim: ModelWorkLedgerRowRecord,
    rows: tuple[ModelWorkLedgerRowRecord, ...],
    lane: str,
    ticket: str,
) -> ModelWorkLedgerRowRecord | None:
    """The parent's last approval after the CLAIM, in ledger order where the answer carries it."""
    parent = _cell(claim.raw_row, "parent")
    if not parent:
        return None
    found = [r for r in rows if _is_approval(r.raw_row, parent, lane, ticket)]
    if all(
        r.ledger_seq is not None or r.legacy_ordinal is not None
        for r in (claim, *found)
    ):
        after = sorted(
            (r for r in found if _order_key(r) > _order_key(claim)), key=_order_key
        )
    else:
        after = sorted(
            (r for r in found if r.row_ts >= claim.row_ts), key=lambda r: r.row_ts
        )
        seconds = [r.row_ts for r in (claim, *after)]
        if len(set(seconds)) != len(seconds):
            raise _UnreadListError(
                "authorised list not read: approvals not read, order indeterminate "
                "within one second"
            )
    return after[-1] if after else None


def _strict_delivers(document: dict[str, object]) -> tuple[str, ...]:
    """The contract's explicit list, or ``()`` where it is absent or empty.

    A list that is malformed or names a label twice, in any spelling, is not judged.
    """
    try:
        listed = read_header(document).delivers
    except UnreadableError as exc:
        raise _UnreadListError(f"delivers not judged: {exc}") from exc
    if not listed:
        return ()
    codes = {code.value for code in scope_codes(listed)}
    labels = tuple(_spell(value) for value in listed)
    if "DISTINCT_SCOPE" not in codes or len(set(labels)) != len(labels):
        why = ", ".join(sorted(codes - {"DISTINCT_SCOPE"}))
        raise _UnreadListError(f"delivers not judged: {why or 'a label named twice'}")
    return labels


def _delivered_labels(
    request: ModelRsdHandoverCheckRequest, document: dict[str, object]
) -> tuple[str, ...]:
    """What the contract at HEAD delivers: its list, else every criterion of the live ticket."""
    listed = _strict_delivers(document)
    if listed:
        return listed
    read = BusTicketReader(
        bus_lane=request.ticket_bus_lane,
        timeout_seconds=request.ticket_read_timeout_s,
    ).read(request.ticket)
    labels = tuple(map(_spell, requirements_by_label(read.description or "")))
    if not labels:
        raise _UnreadListError(
            "ticket labels not read: "
            f"{read.unavailable_reason or 'the ticket lists no labelled criterion'}"
        )
    return labels


def _delivered_by_claims(
    document: dict[str, object],
) -> tuple[tuple[DeliveredBy, ...], tuple[str, ...]]:
    """The contract's live ``delivered_by`` entries, and why any raw one does not count.

    Each raw entry is read by Core's model first; a retired (item, label) pair counts no more.
    """
    raw = document.get("dod_evidence")
    items = raw if isinstance(raw, list) else []
    kept: list[dict[str, object]] = []
    refused: list[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("delivered_by"), list):
            continue
        item_id = str(item.get("id") or f"dod_evidence[{index}]")
        valid: list[object] = []
        for record in item["delivered_by"]:
            try:
                ModelContractDeliveredBy.model_validate(record)
            except ValidationError as exc:
                error = exc.errors()[0]
                where = ".".join(map(str, error["loc"]))
                refused.append(
                    f"{item_id}: a delivered_by entry does not count, {where}: {error['msg']}"
                )
            else:
                valid.append(record)
        kept.append({"id": item_id, "delivered_by": valid})
    retired = {(r.item, _spell(r.label)) for r in resolve_retirements(items).applied}
    live = tuple(
        entry
        for entry in delivered_by_entries(kept)
        if (entry.item_id, _spell(entry.label)) not in retired
    )
    return live, tuple(refused)


def origin_url_of(worktree: Path) -> str:
    """The URL of the worktree's origin, or "" when it has none."""
    done = subprocess.run(
        ["git", "-C", str(worktree), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def repository_of(worktree: Path) -> str:
    """The repository's name from its origin, so a worktree folder may have any name."""
    url = origin_url_of(worktree)
    return url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")


def _last_line(
    verdict: EnumHandoverVerdict,
    item: str,
    why: str,
    unlisted: list[str],
    owed: tuple[ModelRsdOwedTest, ...] | None,
    hosted: tuple[ModelRsdHostedCommand, ...] = (),
) -> str:
    """The line printed last. A READY line names what delivers lacks and another change holds.

    It names each hosted test command still owed, and ends with the count of owed tests or says
    that the tests were never chosen.
    """
    named = owed_names(hosted)
    tail = f" hosted-owed={len(named)} [{' | '.join(named)}]" if named else ""
    tail += f" owed={'not-selected' if owed is None else len(owed)}"
    if verdict is EnumHandoverVerdict.NOT_READY:
        return f"RSD-HANDOVER NOT-READY item={item}{tail}"
    if verdict is EnumHandoverVerdict.CANNOT_CHECK:
        return f"RSD-HANDOVER CANNOT-CHECK why={why}{tail}"
    return "; ".join(("RSD-HANDOVER READY", *unlisted)) + tail


def _present_repository(origin_url: str) -> str:
    """``owner/name`` of a git origin URL with a host, else ``""``.

    Accepts scheme://[user@]host[:port]/owner/name and user@host:owner/name, with an optional
    trailing ``.git`` and ``/``. A local path, a file:/// URL or another number of path
    segments names none.
    """
    match = re.fullmatch(
        r"(?:(?!file:)[A-Za-z][A-Za-z0-9+.-]*://[^/]+/|[^/@:\s]+@[^/:\s]+:)"
        r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?",
        origin_url.strip(),
    )
    return f"{match[1]}/{match[2]}" if match else ""


def _full_change(change: str) -> tuple[str, int]:
    """``("owner/repo", n)`` of ``[owner/]repo#n``; a bare repo gets the owner OmniNode-ai."""
    parsed = parse_change(change.strip())
    if parsed is None:
        raise ValueError(f"malformed change reference: {change!r}")
    match = re.fullmatch(r"(?:([^/\s#]+)/)?([^/\s#]+)#(\d+)", parsed)
    if not match:
        raise ValueError(f"malformed change reference: {change!r}")
    owner, repo, number = match.groups()
    return (f"{owner}/{repo}" if owner else f"OmniNode-ai/{repo}", int(number))


def _own_number(source: str, present: str) -> int | None:
    """This repository's one pull request number named in ``source``, else None.

    ``source`` holds references separated by commas or spaces, each read by parse_change.
    Other repositories are ignored, repositories compare without regard to capitals, a
    repeated number counts once, a malformed token holding ``#`` or an empty ``present``
    gives None.
    """
    if not present:
        return None
    numbers: set[int] = set()
    for token in re.split(r"[\s,]+", source.strip()):
        if not token:
            continue
        try:
            repo, number = _full_change(token)
        except Exception:
            if "#" in token:
                return None
            continue
        if repo.casefold() == present.casefold():
            numbers.add(number)
    if len(numbers) == 1:
        return next(iter(numbers))
    return None


def _judge_elsewhere(
    changes: tuple[str, ...], present: str, own: int | None
) -> tuple[tuple[str, ...], str]:
    """The references of one label that count, and why it is not judged when none does.

    Counting references are written owner/repo#n, once each, in order. Another repository than
    ``present`` counts always; this one counts when ``own`` is known and differs, never when
    equal. An empty ``present`` judges nothing: "not judged: origin repository not read". An
    unknown ``own`` for this repository: "not judged: own pull request not named, no pr= cell
    of <present> on the CLAIM and no --pr". The reason is "" when anything counts.
    """
    if not changes:
        return ((), "")
    if not present:
        return ((), "not judged: origin repository not read")
    counted: list[str] = []
    seen: set[str] = set()
    for change in changes:
        try:
            repo, number = _full_change(change)
        except Exception:
            continue
        if repo.casefold() == present.casefold() and (own is None or number == own):
            continue
        key = f"{repo}#{number}"
        if key.casefold() in seen:
            continue
        seen.add(key.casefold())
        counted.append(key)
    if counted:
        return (tuple(counted), "")
    if own is None:
        return (
            (),
            f"not judged: own pull request not named, no pr= cell of {present} "
            "on the CLAIM and no --pr",
        )
    return ((), "")


class _HostedFrom(NamedTuple):
    """What the hosted commands are judged from, after the parts ran."""

    root: Path
    changed: tuple[str, ...]
    base: str
    head: str
    run: ChangeRuns
    head_branch: str | None


def _hosted(source: _HostedFrom, notes: list[str]) -> tuple[ModelRsdHostedCommand, ...]:
    """The hosted test commands of the tree, each ran, owed or not for this change."""
    commands = hosted_commands(
        source.root,
        changed=source.changed,
        base_branch=source.base,
        head_branch=source.head_branch,
        head=source.head,
        runs=[
            ModelRsdRanTests(head=source.head, selectors=selectors)
            for selectors in source.run.whole.values()
            if selectors
        ],
    )
    states = Counter(command.state.value for command in commands)
    if commands:
        counted = ", ".join(f"{state} {states[state]}" for state in sorted(states))
        notes.append(f"hosted test commands: {counted}")
    reasons = Counter(c.why for c in commands if c.state is EnumHostedCommandState.OWED)
    notes += [f"hosted owed: {count}, {why}" for why, count in sorted(reasons.items())]
    return commands


def _declared_tests(
    checks: ModelRsdRepositoryChecks, changed: list[str]
) -> tuple[str, ...]:
    """The tests declared for every change, then those a changed path triggers, once each."""
    triggered = [
        test
        for entry in checks.tests_on_change
        if any(
            fnmatchcase(path, pattern)
            for path in changed
            for pattern in entry.changed_globs
        )
        for test in entry.tests
    ]
    return tuple(dict.fromkeys((*checks.tests, *triggered)))


def _timed(part: Part) -> tuple[list[Red], float]:
    started = time.monotonic()
    return part[1](), time.monotonic() - started


class _PassedParts:
    """The parts that passed on this very tree, base, settings and selectors, beside the git data.

    A second run on an unchanged tree (after a time limit, or a commit that changed only its
    message) takes them over; any change of the tree, the base, a setting, the selection's
    version or the ordered selectors starts from nothing. The record only saves time: one that
    cannot be read or written is named and changes no verdict.
    """

    def __init__(
        self, runner: BoundedCommands, base: str, settings: str, notes: list[str]
    ) -> None:
        tree = runner.git("rev-parse", "HEAD^{tree}")
        self._head = runner.git("rev-parse", "HEAD")
        self._key = f"{_SELECTION_VERSION} {tree} {base} {settings}"
        name = runner.git("rev-parse", "--git-path", "rsd-handover-passed.json")
        self._path = runner.root / name
        self._names: set[str] = set()
        self._whole: dict[str, tuple[str, ...]] = {}
        if not self._path.is_file():
            return
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
            if document.get("key") == self._key:
                self._names = set(document["passed"])
                # A tree pass may be reused after a message-only commit, but its tests
                # were not executed at the new head.
                if document.get("head") == self._head:
                    self._whole = {
                        key: tuple(values)
                        for key, values in document["whole"].items()
                        if isinstance(values, list)
                        and all(isinstance(v, str) for v in values)
                    }
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            notes.append(f"pass record not read: {type(exc).__name__}")

    @staticmethod
    def _entry(name: str, selected: Sequence[str]) -> str:
        return json.dumps([name, *selected])

    def holds(self, name: str, selected: Sequence[str]) -> bool:
        return self._entry(name, selected) in self._names

    def add(
        self, name: str, selected: Sequence[str], executed: tuple[str, ...]
    ) -> None:
        key = self._entry(name, selected)
        self._names.add(key)
        if executed:
            self._whole[key] = executed

    def executed(self, name: str, selected: Sequence[str]) -> tuple[str, ...]:
        return self._whole.get(self._entry(name, selected), ())

    def write(self, notes: list[str]) -> None:
        try:
            self._path.write_text(
                json.dumps(
                    {
                        "key": self._key,
                        "passed": sorted(self._names),
                        "head": self._head,
                        "whole": self._whole,
                    }
                ),
                "utf-8",
            )
        except OSError as exc:
            notes.append(f"pass record not written: {type(exc).__name__}: {self._path}")
