# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which clauses of a delivered requirement could break without a bound test noticing (OMN-28559).

The ticket's contract names a file of clauses with its digest. Each clause carries one planted
fault and the bound test that must go red. In a throwaway copy of the head each bound item runs
clean, then once per fault. The reading is printed; it changes no verdict of the hand-over check.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml

from omnimarket.delegated_test_loop.must_fail_control import is_test_side_path
from omnimarket.models.installed_wheel_import_check import TEST_SUPPORT_FOLDERS
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    ProtocolDodTicketCriteriaReader,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import DispatchBudget
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_clause_faults import (
    ModelClause,
    ModelClauseFaultReport,
    ModelClauseFaultRequest,
    ModelClauseFile,
    ModelClauseFileRef,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    ModelRsdRepositoryChecks,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
    CannotCheckError,
    TimeLimitError,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    ChangeParts,
    PytestRun,
    junit_cases,
    pytest_run,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.clause_failure import (
    FailureFacts,
    judge_failure,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.failure_facts_plugin import (
    PROPERTY as _FACTS_PROPERTY,
)
from omnimarket.occ_contract_pin import (
    canonical_ac_label,
    criteria_by_label,
    criterion_hash,
    normalise_criterion,
)

_PREFIX = "clause-faults:"
# The arm cell of a job that is in no arm of the registered comparison.
_OUTSIDE_ARMS = "none"
# Every file pytest reads its settings or plugins from, at any depth. Source: pytest's
# "Configuration" reference (pytest.toml, .pytest.toml, pytest.ini, .pytest.ini, pyproject.toml,
# tox.ini, setup.cfg) and its "conftest.py: local per-directory plugins".
_PYTEST_FILES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
    "conftest.py",
)
# What a fault never touches: tests, what configures and runs them, and what records evidence.
_PROTECTED_NAMES = (*_PYTEST_FILES, "uv.lock", ".pre-commit-config.yaml")
_PROTECTED_FOLDERS = (
    "scripts/ci/",
    "scripts/hooks/",
    "scripts/validation/",
    ".github/",
    "contracts/",
    "docs/evidence/",
    "drift/",
    "config/test_file_durations",
    "src/omnimarket/nodes/node_rsd_handover_check_effect/services/clause_faults.py",
    "src/omnimarket/nodes/node_rsd_handover_check_effect/services/clause_failure.py",
    "src/omnimarket/nodes/node_rsd_handover_check_effect/services/failure_facts_plugin.py",
)
_PLUGIN = "rsd_failure_facts"
_TAIL_LINES = 5


class _RefusedError(Exception):
    """The clause file is refused whole, under one name."""

    def __init__(self, name: str, detail: str) -> None:
        super().__init__(f"{name}: {detail}")


class _NotJudgedError(Exception):
    """No reading was taken; the message says why."""


def classify_fault_run(
    junit_xml: str, test_id: str, assertion: str, test_file: Path
) -> str:
    """``caught``, ``not judged: <reason>``, or why the fault run does not count as caught.

    Only the intended test's own parameter case catches, when the assert statement of the test
    file that carries ``assertion`` was reached and found false.
    """
    if not junit_xml.strip() or not list(ET.fromstring(junit_xml).iter("testcase")):
        return "the run produced no report"
    everything = list(ET.fromstring(junit_xml).iter("testcase"))
    for case in everything:
        error = case.find("error")
        if error is not None and (
            (error.get("message") or "") == "collection failure"
            or not case.get("classname")
        ):
            return "a failed import or collection"
    intended = junit_cases(junit_xml, test_id)
    if "[" not in test_id:
        names = {case.get("name") for case in intended}
        if len(names) > 1:
            return (
                f"not judged: the test has {len(names)} parameter cases "
                "and the clause names none"
            )
    if any(case.find("error") is not None for case in intended):
        return "the intended test errored at setup"
    test_name = "::".join(test_id.partition("[")[0].split("::")[1:])
    found = [
        judge_failure(_facts(case), test_file, test_name, assertion)
        for case in intended
        if case.find("failure") is not None
    ]
    if found:
        return next((word for word in found if word != "caught"), "caught")
    if any(
        case.find("failure") is not None or case.find("error") is not None
        for case in everything
    ):
        return "a sibling test failed"
    if not intended or any(case.find("skipped") is not None for case in intended):
        return "the intended test did not run"
    return "the intended test passed"


def _facts(case: ET.Element) -> FailureFacts | None:
    """What the plugin recorded for one case; the last record is the plugin's own."""
    values = [
        prop.get("value") or ""
        for prop in case.iter("property")
        if prop.get("name") == _FACTS_PROPERTY
    ]
    if not values:
        return None
    return FailureFacts(**json.loads(values[-1]))


class ClauseFaultReading:
    """Run the planted faults of one clause file and print what the bound tests noticed."""

    copy_type: type[_Copy]

    def __init__(self, reader: ProtocolDodTicketCriteriaReader) -> None:
        self._reader = reader

    def report(self, request: ModelClauseFaultRequest) -> ModelClauseFaultReport:
        try:
            return self._report(request)
        except _RefusedError as exc:
            line = f"{_PREFIX} refused {exc}"
        except _NotJudgedError as exc:
            line = f"{_PREFIX} not judged: {exc}"
        except CannotCheckError as exc:
            line = f"{_PREFIX} not judged: {exc}"
        return ModelClauseFaultReport(
            correlation_id=request.correlation_id, lines=(" ".join(line.split()),)
        )

    def _report(self, request: ModelClauseFaultRequest) -> ModelClauseFaultReport:
        root = Path(request.worktree).resolve()
        contract_path = root / f"contracts/{request.ticket}.yaml"
        if not contract_path.is_file():
            return ModelClauseFaultReport(correlation_id=request.correlation_id)
        contract = yaml.safe_load(contract_path.read_text(encoding="utf-8")) or {}
        if "clause_faults" not in contract:
            return ModelClauseFaultReport(correlation_id=request.correlation_id)
        if request.arm != _OUTSIDE_ARMS:
            raise _NotJudgedError(
                f"the job is in arm {request.arm}"
                if request.arm
                else "the job's arm was not given; only a job of arm none is judged"
            )
        limit_s = request.fault_time_limit_s
        most = request.faults_per_criterion_max
        if limit_s is None or most is None:
            unread = [
                key
                for key, value in (
                    ("clause_fault_time_limit_s", limit_s),
                    ("clause_faults_per_criterion_max", most),
                )
                if value is None
            ]
            raise _NotJudgedError(
                f"the settings store holds no readable {' and '.join(unread)}"
            )
        budget = DispatchBudget(request.budget_s)
        runner = BoundedCommands(root, budget, _TAIL_LINES)
        if runner.git("status", "--porcelain", "--untracked-files=normal"):
            raise _NotJudgedError("the worktree is not clean")
        clauses, delivered, bound, items = self._pinned(request, runner, contract)

        lines: list[str] = []
        totals = {"caught": 0, "not caught": 0, "unproven": 0}

        def say(where: str, word: str, detail: str, text: str = "") -> None:
            totals[word] += 1
            tail = f": {' '.join(text.split())}" if text else ""
            lines.append(f"{_PREFIX} {where} {word}{detail}{tail}")

        with self.copy_type(runner) as copy:
            for label in delivered:
                if not bound.get(label):
                    say(label, "unproven", ", no binding")
                    continue
                if not clauses.get(label):
                    say(label, "unproven", ", no clause in the file")
                    continue
                planted = 0
                for number, clause in enumerate(clauses[label], start=1):
                    where = f"{label} [{number}]"
                    if clause.fault is None:
                        say(where, "unproven", ", no fault", clause.text)
                        continue
                    planted += 1
                    if planted > most:
                        say(
                            where,
                            "unproven",
                            f", over the limit of {most} faults per criterion",
                            clause.text,
                        )
                        continue
                    started = time.monotonic()
                    word, reason = copy.try_fault(items[clause.item], clause, limit_s)
                    spent = f" ({time.monotonic() - started:.0f}s)"
                    detail = f"{spent}, {reason}" if reason else spent
                    say(where, word, detail, clause.text)
        lines.append(
            f"{_PREFIX} total criteria={len(delivered)} caught={totals['caught']} "
            f"not_caught={totals['not caught']} unproven={totals['unproven']}"
        )
        return ModelClauseFaultReport(
            correlation_id=request.correlation_id,
            lines=tuple(lines),
            caught=totals["caught"],
            not_caught=totals["not caught"],
            unproven=totals["unproven"],
        )

    def _pinned(
        self,
        request: ModelClauseFaultRequest,
        runner: BoundedCommands,
        contract: dict[str, Any],
    ) -> tuple[
        dict[str, tuple[ModelClause, ...]],
        list[str],
        dict[str, set[str]],
        dict[str, dict[str, Any]],
    ]:
        """The file's clauses, the delivered labels, their bound items and all items.

        Everything the file pins is compared first; one mismatch refuses the whole file.
        """
        root = runner.root
        try:
            ref = ModelClauseFileRef.model_validate(contract["clause_faults"])
            path = (root / ref.file).resolve()
            if not path.is_relative_to(root):
                raise _RefusedError(
                    "file-invalid", "the clause file is outside the tree"
                )
            data = path.read_bytes()
        except (ValueError, OSError) as exc:
            raise _RefusedError("file-invalid", type(exc).__name__) from None
        if hashlib.sha256(data).hexdigest() != ref.sha256:
            raise _RefusedError("digest-changed", f"{ref.file} is not the named digest")
        try:
            document = ModelClauseFile.model_validate(yaml.safe_load(data))
        except (ValueError, yaml.YAMLError) as exc:
            raise _RefusedError("file-invalid", str(exc)[:200]) from None
        self._same_code(runner, document.head, request.ticket, ref.file)

        items = {
            str(item.get("id")): item
            for item in contract.get("dod_evidence") or ()
            if isinstance(item, dict)
        }
        read = self._reader.read(request.ticket)
        if not (read.description or "").strip():
            raise _NotJudgedError(
                f"the live criteria of {request.ticket} could not be read"
            )
        live = criteria_by_label(read.description or "")
        named = (canonical_ac_label(str(x)) for x in contract.get("delivers") or ())
        delivered = list(dict.fromkeys(x for x in named if x)) or list(live)
        bound: dict[str, set[str]] = {}
        for item_id, item in items.items():
            for claimed in item.get("binds_ac") or ():
                bound.setdefault(canonical_ac_label(str(claimed)), set()).add(item_id)

        clauses: dict[str, tuple[ModelClause, ...]] = {}
        for criterion in document.criteria:
            label = criterion.label
            if label in clauses:
                raise _RefusedError("duplicate-criterion", label)
            if label not in delivered or label not in live:
                raise _RefusedError("criterion-not-delivered", label)
            if criterion.revision != criterion_hash(live[label]):
                raise _RefusedError("criterion-revision-moved", label)
            for clause in criterion.clauses:
                words = normalise_criterion(clause.text)
                if not words or words not in normalise_criterion(live[label]):
                    raise _RefusedError(
                        "clause-not-criterion-text", f"{label} {clause.text!r}"
                    )
                if clause.fault is None:
                    continue
                if _protected(clause.fault.file, ref.file):
                    raise _RefusedError(
                        "fault-touches-protected-file", f"{label} {clause.fault.file}"
                    )
                if clause.item not in bound.get(label, set()) or (
                    clause.item not in items
                ):
                    raise _RefusedError("item-not-bound", f"{label} {clause.item}")
            clauses[label] = criterion.clauses
        return clauses, delivered, bound, items

    @staticmethod
    def _same_code(
        runner: BoundedCommands, pinned: str, ticket: str, clause_file: str
    ) -> None:
        """The head, or an ancestor of it that differs only in the two naming files.

        The commit that holds the clause file cannot name itself.
        """
        head = runner.git("rev-parse", "HEAD")
        if pinned == head:
            return
        code, _ = runner.run(
            [
                "git",
                "-C",
                str(runner.root),
                "merge-base",
                "--is-ancestor",
                pinned,
                head,
            ],
            "git merge-base",
        )
        if code == 0:
            changed = runner.git("diff", "--name-only", "--no-renames", pinned, head)
            if set(changed.splitlines()) <= {clause_file, f"contracts/{ticket}.yaml"}:
                return
        raise _RefusedError(
            "another-head", f"the file pins {pinned}, the head is {head}"
        )


def _protected(path: str, clause_file: str) -> bool:
    parts = Path(path).parts
    return (
        Path(path).is_absolute()
        or ".." in parts
        or not {"test", *TEST_SUPPORT_FOLDERS}.isdisjoint(parts[:-1])
        or is_test_side_path(path)
        or Path(path).name in _PROTECTED_NAMES
        or Path(path).as_posix().startswith(_PROTECTED_FOLDERS)
        or Path(path).as_posix() == Path(clause_file).as_posix()
    )


class _Copy:
    """One throwaway copy of the head; it is put back and cleared before every run."""

    def __init__(self, runner: BoundedCommands) -> None:
        self._runner = runner
        self._clean: dict[str, str] = {}

    def __enter__(self) -> _Copy:
        self._scratch = tempfile.TemporaryDirectory(prefix="rsd-faults-")
        self._folder = Path(self._scratch.name).resolve()
        self._tree = self._folder / "copy"
        self._plugins = self._folder / "plugin"
        self._plugins.mkdir()
        plugin = Path(__file__).with_name("failure_facts_plugin.py")
        (self._plugins / f"{_PLUGIN}.py").write_bytes(plugin.read_bytes())
        self._runner.git("worktree", "add", "-q", "--detach", str(self._tree), "HEAD")
        self._parts = ChangeParts(
            self._runner, "HEAD", ModelRsdRepositoryChecks(), self._folder, []
        )
        return self

    def __exit__(self, *_: object) -> None:
        self._runner.git_unbounded("worktree", "remove", "--force", str(self._tree))
        self._scratch.cleanup()

    def try_fault(
        self, item: dict[str, Any], clause: ModelClause, limit_s: float
    ) -> tuple[str, str]:
        """``caught``, ``not caught`` or ``unproven``, and the reason for the last two."""
        runs = _pytest_runs(item)
        if not runs:
            return "unproven", "the item has no pytest run of this tree"
        if self._runner.budget.exhausted():
            return "unproven", "the check's time limit passed"
        fault = clause.fault
        if fault is None:
            return "unproven", "no fault"
        try:
            unclean = self._clean_run(str(item.get("id")), runs, clause.test, limit_s)
            if unclean:
                return "not caught", unclean
            self._restore()
            target = (self._tree / fault.file).resolve()
            if not target.is_relative_to(self._tree) or not target.is_file():
                return "not caught", "the fault does not apply"
            source = target.read_bytes()
            find = fault.find.encode()
            if source.count(find) != 1 or fault.find == fault.replace:
                return "not caught", "the fault does not apply"
            target.write_bytes(source.replace(find, fault.replace.encode()))
            _, xml = self._run(runs, limit_s)
        except TimeLimitError:
            if self._runner.budget.exhausted():
                return "unproven", "the check's time limit passed"
            return "not caught", "the run passed the time limit"
        test_file = self._tree / clause.test.partition("::")[0]
        found = classify_fault_run(xml, clause.test, clause.assertion, test_file)
        if found == "caught":
            return "caught", ""
        if found.startswith("not judged"):
            return "unproven", found
        return "not caught", found

    def _clean_run(
        self, item: str, runs: list[PytestRun], test_id: str, limit_s: float
    ) -> str:
        """Why the run without a fault does not allow a catch, else empty."""
        key = f"{item} {test_id}"
        if key not in self._clean:
            self._restore()
            code, xml = self._run(runs, limit_s)
            cases = junit_cases(xml, test_id)
            if code != 0:
                self._clean[key] = "the clean run did not pass"
            elif not cases or any(e.tag in _UNCLEAN for c in cases for e in c):
                self._clean[key] = "the intended test did not run clean"
            else:
                self._clean[key] = ""
        return self._clean[key]

    def _restore(self) -> None:
        """The head as committed, with no compiled file left."""
        self._runner.git("reset", "-q", "--hard", cwd=self._tree)
        self._runner.git("clean", "-qfdx", cwd=self._tree)

    def _run(self, runs: list[PytestRun], limit_s: float) -> tuple[int, str]:
        """The item's own pytest runs in the copy: the worst exit code and their reports."""
        shadowed = self._parts.shadowed_in(self._tree)
        if shadowed is not None:
            raise _NotJudgedError(shadowed)
        budget = DispatchBudget(min(limit_s, self._runner.budget.remaining_s()))
        runner = BoundedCommands(self._tree, budget, _TAIL_LINES)
        env = {
            **self._parts.control_env(self._tree),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        env["PYTHONPATH"] = os.pathsep.join((str(self._plugins), env["PYTHONPATH"]))
        worst, suites = 0, []
        for run in runs:
            report = self._folder / f"run-{uuid4().hex}.xml"
            code, _ = runner.run(
                [
                    *(run.launcher or (self._parts.python, "-m", "pytest")),
                    *run.arguments,
                    "-p",
                    "no:cacheprovider",
                    "-p",
                    _PLUGIN,
                    f"--junitxml={report}",
                ],
                "fault run",
                env=env,
            )
            worst = worst or code
            if report.is_file():
                suites += list(ET.fromstring(report.read_bytes()).iter("testsuite"))
        merged = ET.Element("testsuites")
        merged.extend(suites)
        return worst, ET.tostring(merged, encoding="unicode")


def _pytest_runs(item: dict[str, Any]) -> list[PytestRun]:
    runs: list[PytestRun] = []
    for check in item.get("checks") or ():
        value = check.get("check_value")
        if check.get("check_type") != "test_passes" or not isinstance(value, str):
            continue
        run = pytest_run(value)
        if run is not None and check.get("cwd") in (None, "."):
            runs.append(run)
    return runs


ClauseFaultReading.copy_type = _Copy
_UNCLEAN = ("failure", "error", "skipped")


__all__ = ["ClauseFaultReading", "classify_fault_run"]
