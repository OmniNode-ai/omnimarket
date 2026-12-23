# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the repository's own checks at the pushed commit, before the hand-over (OMN-28204).

The test selection is the repository's ``scripts/ci/detect_test_paths.py``; the contract checks are
``contract_prerequisite``, the evidence-binds check and the DoD ``EvidenceCollector``. None is copied here.
Anything that cannot run, is refused or passes the time limit is CANNOT-CHECK, never READY.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.adapters.readers import (
    git_show,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DispatchBudget,
    dispatch_budget,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
)

SELECTOR = Path("scripts/ci/detect_test_paths.py")
# The pytest arguments of the repository's own smart-tests hook.
SELECTOR_PYTEST_ARGS = ("-m", "not kafka", "--ignore=tests/integration")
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
_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR)\s+(\S+)", re.MULTILINE)
_REFUSED_COMMAND = ("INVALID_CHECK_VALUE_NOT_A_COMMAND", "cwd ")


class _CannotCheckError(Exception):
    """A check could not run; the message is the verdict's ``why``."""


class _NotReadyError(Exception):
    def __init__(self, item: str, tail: str) -> None:
        super().__init__(item)
        self.item = item
        self.tail = tail


class HandlerRsdHandoverCheck:
    """Refuse an unpushed or dirty tree, then run the selected tests and the contract's checks."""

    def handle(
        self, request: ModelRsdHandoverCheckRequest
    ) -> ModelRsdHandoverCheckResult:
        notes: list[str] = []
        verdict, item, why, tail = EnumHandoverVerdict.READY, "", "", ""
        try:
            with dispatch_budget(request.time_limit_s) as budget:
                self._check(request, budget, notes)
                if budget.exhausted():
                    raise _CannotCheckError(
                        f"time limit of {request.time_limit_s:g}s passed"
                    )
        except _NotReadyError as exc:
            verdict, item, tail = EnumHandoverVerdict.NOT_READY, exc.item, exc.tail
        except _CannotCheckError as exc:
            verdict, why = EnumHandoverVerdict.CANNOT_CHECK, str(exc)
        except Exception as exc:  # a checker that raised reached no verdict
            verdict = EnumHandoverVerdict.CANNOT_CHECK
            why = f"a checker raised {type(exc).__name__}: {exc}"
        return ModelRsdHandoverCheckResult(
            correlation_id=request.correlation_id,
            verdict=verdict,
            item=item,
            why=" ".join(why.split()),
            tail=tail,
            notes=tuple(notes),
        )

    def _check(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
    ) -> None:
        lines = request.output_tail_lines
        root = Path(request.worktree).resolve()
        if not root.is_dir():
            raise _CannotCheckError(f"worktree is not a directory: {request.worktree}")
        if self._git(root, budget, "status", "--porcelain", "--untracked-files=normal"):
            raise _CannotCheckError("worktree is not clean; commit and push first")
        if not self._git(root, budget, "branch", "-r", "--contains", "HEAD"):
            raise _CannotCheckError("HEAD is on no remote branch; push it first")
        base = self._git(root, budget, "merge-base", request.base, "HEAD")

        rel = f"contracts/{request.ticket}.yaml"
        if not (root / rel).is_file():
            raise _CannotCheckError(f"missing contract {rel}")
        # The static checks run first: they execute nothing, so a contract fault is
        # named even when the tests would use up the time limit.
        self._static_contract_checks(request.ticket, root, rel, base, budget, lines)
        self._selected_tests(root, request, budget, notes)
        self._evidence_checks(request.ticket, root / rel, lines, notes)

    def _static_contract_checks(
        self,
        ticket: str,
        root: Path,
        rel: str,
        base: str,
        budget: DispatchBudget,
        lines: int,
    ) -> None:
        text = (root / rel).read_text(encoding="utf-8")
        base_text = git_show(root, base, rel)
        refusal = contract_prerequisite(ticket, text, base_text=base_text)
        if refusal is not None:
            if "INVALID_CHECK_VALUE_NOT_A_COMMAND" in refusal:
                raise _CannotCheckError(f"refused command: {refusal}")
            unbound = re.search(r"unbound acceptance criteria: (.+)$", refusal)
            item = f"{rel}:unbound:{unbound[1].replace(' ', '')}" if unbound else rel
            raise _NotReadyError(item, refusal)
        # The evidence-binds check, by the command CI and pre-commit run.
        code, output = self._run(
            [
                sys.executable,
                "-m",
                "omnimarket.nodes.node_dod_evidence_binds_check_compute",
                "--root",
                str(root),
                "--base-ref",
                base,
                rel,
            ],
            root,
            budget,
            "evidence-binds check",
        )
        if code == 0:
            return
        if "::error" in output:
            raise _NotReadyError(f"{rel}:evidence-binds", self._tail(output, lines))
        raise _CannotCheckError(
            f"the evidence-binds check exited {code}: {self._tail(output, lines)}"
        )

    def _selected_tests(
        self,
        root: Path,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
    ) -> None:
        lines = request.output_tail_lines
        changed = self._git(
            root,
            budget,
            "diff",
            "--name-only",
            "--no-renames",
            f"{request.base}...HEAD",
        ).splitlines()
        python = (
            ["uv", "run", "python"]
            if (root / "uv.lock").is_file()
            else [sys.executable]
        )
        if (root / SELECTOR).is_file():
            paths = self._select(root, python, changed, budget, lines, notes)
            extra: tuple[str, ...] = SELECTOR_PYTEST_ARGS
        else:
            paths = [
                p
                for p in changed
                if p.startswith("tests/")
                and Path(p).suffix == ".py"
                and (Path(p).name.startswith("test_") or p.endswith("_test.py"))
                and (root / p).is_file()
            ]
            extra = ()
            notes.append(
                f"this repository has no test selector; changed test files: {len(paths)}"
            )
        if not paths:
            notes.append("no test path was selected, so no test ran")
            return
        code, output = self._run(
            [*python, "-m", "pytest", *paths, "-q", *extra], root, budget, "tests"
        )
        if code == 0:
            notes.append(f"tests passed: {' '.join(paths)}")
            return
        failed = _FAILED_TEST.search(output)
        if failed:
            raise _NotReadyError(failed[1], self._tail(output, lines))
        raise _CannotCheckError(
            f"pytest exited {code} and named no failing test: {self._tail(output, lines)}"
        )

    def _select(
        self,
        root: Path,
        python: list[str],
        changed: list[str],
        budget: DispatchBudget,
        lines: int,
        notes: list[str],
    ) -> list[str]:
        branch = self._git(root, budget, "rev-parse", "--abbrev-ref", "HEAD")
        with tempfile.TemporaryDirectory(prefix="rsd-handover-") as scratch:
            changed_file = Path(scratch) / "changed.txt"
            changed_file.write_text("".join(f"{p}\n" for p in changed), "utf-8")
            code, output = self._run(
                [
                    *python,
                    "-m",
                    "scripts.ci.detect_test_paths",
                    "--changed-files-from",
                    str(changed_file),
                    "--ref-name",
                    branch,
                    "--event-name",
                    "pull_request",
                    "--feature-flag",
                    "on",
                ],
                root,
                budget,
                "test selector",
            )
        if code != 0:
            raise _CannotCheckError(
                f"the test selector exited {code}: {self._tail(output, lines)}"
            )
        for line in reversed(output.splitlines()):
            if line.startswith("{"):
                selection = json.loads(line)
                if selection["is_full_suite"]:
                    notes.append(
                        f"selector chose the full suite: {selection.get('full_suite_reason')}"
                    )
                    return ["tests/"]
                return [p for p in selection["selected_paths"] if (root / p).exists()]
        raise _CannotCheckError("the test selector printed no selection")

    def _evidence_checks(
        self,
        ticket: str,
        contract: Path,
        lines: int,
        notes: list[str],
    ) -> None:
        collector = EvidenceCollector()
        try:
            results = collector.collect(
                ticket,
                contract_path=str(contract),
                execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
            )
        finally:
            collector.close()
        self._judge_evidence(results, lines, notes)

    def _judge_evidence(
        self,
        results: list[ModelEvidenceCheckResult],
        lines: int,
        notes: list[str],
    ) -> None:
        refused: list[str] = []
        for result in results:
            message = result.message or ""
            if result.status is EnumEvidenceCheckStatus.FAILED:
                if any(marker in message for marker in _REFUSED_COMMAND):
                    refused.append(f"{result.evidence_id}: {message}")
                    continue
                raise _NotReadyError(result.evidence_id, self._tail(message, lines))
            if result.status is EnumEvidenceCheckStatus.SKIPPED:
                if message.startswith("NOT_EVALUATED [local_done_gate]"):
                    notes.append(f"{result.evidence_id}: local Done gate item, not run")
                    continue
                refused.append(f"{result.evidence_id}: {message}")
        if refused:
            raise _CannotCheckError(f"evidence item did not run: {refused[0]}")
        verified = sum(r.status is EnumEvidenceCheckStatus.VERIFIED for r in results)
        if not verified:
            raise _CannotCheckError("no evidence item of the contract was verified")
        notes.append(f"evidence items verified: {verified}")

    def _git(self, root: Path, budget: DispatchBudget, *args: str) -> str:
        code, output = self._run(
            ["git", "-C", str(root), *args], root, budget, f"git {args[0]}"
        )
        if code != 0:
            raise _CannotCheckError(
                f"git {' '.join(args)} exited {code}: {output[-300:]}"
            )
        return output.strip()

    @staticmethod
    def _tail(output: str, lines: int) -> str:
        return "\n".join(output.rstrip().splitlines()[-lines:])

    @staticmethod
    def _run(
        argv: list[str], root: Path, budget: DispatchBudget, label: str
    ) -> tuple[int, str]:
        """Run one command under the remaining time; its process group dies with it."""
        if budget.exhausted():
            raise _CannotCheckError(f"time limit passed before the {label}")
        unset = [arg for name in _DROPPED_ENV for arg in ("-u", name)]
        try:
            proc = subprocess.Popen(
                ["env", *unset, *argv],
                cwd=root,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,
            )
        except OSError as exc:
            raise _CannotCheckError(f"the {label} command was refused: {exc}") from None
        try:
            output, _ = proc.communicate(timeout=budget.remaining_s())
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
            raise _CannotCheckError(f"time limit passed during the {label}") from None
        return proc.returncode, output
