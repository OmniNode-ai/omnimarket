# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the repository's own checks at the pushed commit, before the hand-over (OMN-28204).

What runs is the part of CI that one job can carry, the checks that returned most changes first: the
contract's static checks, the hooks and commands only CI runs, the evidence the change adds, and the
tests of the CI selection that read every change or name a changed file. CI runs the rest, and the
notes say how much that is. A red that the base shows too is not this change's.

Anything that cannot run, is refused or passes the time limit is CANNOT-CHECK, never READY; it says
nothing about the change and stops no hand-over.

If the base tip has moved past the merge base, the whole list runs once on HEAD merged with that tip
in a scratch worktree, in place of HEAD alone; a merge conflict is NOT-READY naming the files.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

import yaml

from omnimarket.nodes.node_dod_evidence_binds_check_compute.adapters.readers import (
    git_show,
)
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
    BusTicketReader,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DispatchBudget,
    dispatch_budget,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
    CannotCheckError,
    NotReadyError,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    ChangeParts,
    Red,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.criteria_at_head import (
    check_criteria_at_head,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.repository_tests import (
    plan_tests,
)

Part = tuple[str, Callable[[], list[Red]]]


class HandlerRsdHandoverCheck:
    """Refuse an unpushed or dirty tree, then run the change's checks side by side."""

    def handle(
        self, request: ModelRsdHandoverCheckRequest
    ) -> ModelRsdHandoverCheckResult:
        started = time.monotonic()
        notes: list[str] = []
        verdict, item, why, tail = EnumHandoverVerdict.READY, "", "", ""
        try:
            with dispatch_budget(request.time_limit_s) as budget:
                self._check(request, budget, notes)
        except NotReadyError as exc:
            verdict, item, tail = EnumHandoverVerdict.NOT_READY, exc.item, exc.tail
        except CannotCheckError as exc:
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
            seconds=round(time.monotonic() - started),
        )

    def _check(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
    ) -> None:
        root = Path(request.worktree).resolve()
        if not root.is_dir():
            raise CannotCheckError(f"worktree is not a directory: {request.worktree}")
        runner = BoundedCommands(root, budget, request.output_tail_lines)
        if runner.git("status", "--porcelain", "--untracked-files=normal"):
            raise CannotCheckError("worktree is not clean; commit and push first")
        contract = f"contracts/{request.ticket}.yaml"
        if not runner.git("branch", "-r", "--contains", "HEAD"):
            # Criteria drift needs no push, so it is named before one is asked for.
            if (root / contract).is_file():
                base = runner.git("merge-base", request.base, "HEAD")
                # An unread ticket is not the answer here: the push is asked for first.
                with contextlib.suppress(CannotCheckError):
                    self._criteria_drift(request, root, contract, base)
            raise CannotCheckError("HEAD is on no remote branch; push it first")
        base = runner.git("merge-base", request.base, "HEAD")
        if not (root / contract).is_file():
            raise CannotCheckError(f"missing contract {contract}")
        tip = runner.git("rev-parse", f"{request.base}^{{commit}}")
        if tip == base:
            self._check_tree(request, budget, notes, runner, base, contract, root, base)
            return
        self._check_merged(request, budget, notes, runner, root, contract, base, tip)

    def _check_merged(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
        runner: BoundedCommands,
        root: Path,
        contract: str,
        merge_base: str,
        tip: str,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="rsd-handover-merged-") as tmp:
            code, output = runner.run(
                [
                    "git",
                    "-C",
                    str(runner.root),
                    "merge-tree",
                    "--write-tree",
                    "--name-only",
                    "--no-messages",
                    tip,
                    "HEAD",
                ],
                "merge with the base tip",
            )
            lines = output.splitlines()
            if not lines:
                raise CannotCheckError(f"merge-tree exited {code} with no output")
            if code == 1:
                files = [line for line in lines[1:] if line]
                raise NotReadyError(
                    f"merge-conflict:{','.join(files)}", "\n".join(files)
                )
            if code != 0:
                raise CannotCheckError(
                    f"merge-tree exited {code}: {runner.tail(output)}"
                )
            tree = lines[0]
            commit = runner.git(
                "-c",
                "user.name=rsd-handover",
                "-c",
                "user.email=rsd-handover@example.invalid",
                "commit-tree",
                tree,
                "-p",
                tip,
                "-p",
                "HEAD",
                "-m",
                "head merged with the base tip",
            )
            path = Path(tmp).resolve() / "merged"
            runner.git("worktree", "add", "-q", "--detach", str(path), commit)
            try:
                checked = BoundedCommands(path, budget, request.output_tail_lines)
                notes.append(
                    f"checked head merged with the base tip {tip[:12]}; "
                    "the base moved since the merge base"
                )
                self._check_tree(
                    request,
                    budget,
                    notes,
                    checked,
                    tip,
                    contract,
                    root,
                    merge_base,
                    job_runner=runner,
                )
            finally:
                runner.git_unbounded("worktree", "remove", "--force", str(path))

    def _check_tree(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
        runner: BoundedCommands,
        base: str,
        contract: str,
        criteria_root: Path,
        criteria_base: str,
        job_runner: BoundedCommands | None = None,
    ) -> None:
        job_runner = job_runner or runner
        # The static checks run first and alone: they take seconds and name a contract fault
        # whatever the time limit leaves for the rest.
        self._static_contract_checks(request.ticket, runner, contract, base)
        # An unread ticket is answered last: it hides no red of the other parts. The ticket
        # text is live, so this is read on every run and never taken over from an earlier one.
        unread: CannotCheckError | None = None
        try:
            self._criteria_drift(request, criteria_root, contract, criteria_base)
        except CannotCheckError as exc:
            unread = exc
            notes.append(f"criteria drift: did not finish: {exc}")
        if (runner.root / "uv.lock").is_file():
            code, output = runner.run(
                ["uv", "sync", "-q", "--frozen"], "environment sync"
            )
            if code != 0:
                raise CannotCheckError(
                    f"the environment sync exited {code}: {runner.tail(output)}"
                )
        with tempfile.TemporaryDirectory(prefix="rsd-handover-") as scratch:
            parts = ChangeParts(
                runner, base, request.checks, Path(scratch).resolve(), notes
            )
            settings = request.model_dump_json(
                exclude={"correlation_id", "time_limit_s", "workers"}
            )
            passed = _PassedParts(job_runner, runner, base, settings)
            try:
                parts.prepare()
                self._run_parts(
                    self._parts(request, runner, parts, base, contract, notes),
                    request.workers,
                    passed,
                    notes,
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
        notes: list[str],
    ) -> list[Part]:
        changed = runner.git(
            "diff", "--name-only", "--no-renames", base, "HEAD"
        ).splitlines()
        checks = request.checks
        plan = plan_tests(
            runner,
            changed,
            checks.tests,
            direct_seconds=(
                request.direct_test_seconds
                if checks.direct_test_seconds is None
                else checks.direct_test_seconds
            ),
            heavy_seconds=request.heavy_test_seconds,
        )
        if plan.left:
            notes.append(f"test files left to CI: {len(plan.left)}")
        found: list[Part] = [
            (name, partial(parts.command, name, argv))
            for name, argv in checks.commands.items()
        ]
        # The tests every change runs hold the slowest files, so they take two processes.
        groups = {
            "tests of every change, 1": plan.every[::2],
            "tests of every change, 2": plan.every[1::2],
            "changed tests": plan.changed,
            "tests naming a changed file": plan.direct,
        }
        found += [
            (f"{name} ({len(files)})", partial(parts.tests, files))
            for name, files in groups.items()
            if files
        ]
        found += [(f"hook {h}", partial(parts.hook, h)) for h in checks.hooks]
        found += [
            (f"evidence {item} {value}", partial(parts.evidence, item, value))
            for item, value in parts.evidence_tests(contract)
        ]
        return found

    @staticmethod
    def _run_parts(
        parts: list[Part], workers: int, passed: _PassedParts, notes: list[str]
    ) -> None:
        """Run every part, then answer once: a red before a part that could not run."""
        reds: list[Red] = []
        refused: list[CannotCheckError] = []
        todo = [part for part in parts if not passed.holds(part[0])]
        if len(todo) < len(parts):
            notes.append(f"passed before on this tree: {len(parts) - len(todo)} parts")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for (name, _), future in [(p, pool.submit(_timed, p)) for p in todo]:
                try:
                    found, seconds = future.result()
                except CannotCheckError as exc:
                    refused.append(exc)
                    notes.append(f"{name}: did not finish: {exc}")
                    continue
                reds += found
                notes.append(f"{name}: {len(found)} red in {seconds:.0f}s")
                if not found:
                    passed.add(name)
        passed.write()
        if reds:
            notes += [f"red: {red.item}" for red in reds]
            raise NotReadyError(*reds[0])
        if refused:
            raise refused[0]

    def _criteria_drift(
        self, request: ModelRsdHandoverCheckRequest, root: Path, rel: str, base: str
    ) -> None:
        # ``base`` is the merge base, so the contract there is the one the change started from.
        try:
            check_criteria_at_head(
                request.ticket,
                (root / rel).read_text(encoding="utf-8"),
                git_show(root, base, rel),
                rel,
                BusTicketReader(
                    bus_lane=request.ticket_bus_lane,
                    timeout_seconds=request.ticket_read_timeout_s,
                ),
            )
        except yaml.YAMLError as exc:
            raise CannotCheckError(f"{rel} is not valid YAML: {exc}") from exc

    def _static_contract_checks(
        self, ticket: str, runner: BoundedCommands, rel: str, base: str
    ) -> None:
        root = runner.root
        text = (root / rel).read_text(encoding="utf-8")
        refusal = contract_prerequisite(
            ticket, text, base_text=git_show(root, base, rel)
        )
        if refusal is not None:
            if "INVALID_CHECK_VALUE_NOT_A_COMMAND" in refusal:
                raise CannotCheckError(f"refused command: {refusal}")
            unbound = re.search(r"unbound acceptance criteria: (.+)$", refusal)
            item = f"{rel}:unbound:{unbound[1].replace(' ', '')}" if unbound else rel
            raise NotReadyError(item, refusal)
        # The evidence-binds check, by the command CI and pre-commit run.
        code, output = runner.run(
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
            "evidence-binds check",
        )
        if code == 0:
            return
        if "::error" in output:
            raise NotReadyError(f"{rel}:evidence-binds", runner.tail(output))
        raise CannotCheckError(
            f"the evidence-binds check exited {code}: {runner.tail(output)}"
        )


def _timed(part: Part) -> tuple[list[Red], float]:
    started = time.monotonic()
    return part[1](), time.monotonic() - started


class _PassedParts:
    """The parts that passed on this very tree, base and settings, kept beside the git data.

    A second run on an unchanged tree (after a time limit, or a commit that changed only its
    message) takes them over; any change of the tree, the base or a setting starts from nothing.
    """

    def __init__(
        self,
        job_runner: BoundedCommands,
        runner: BoundedCommands,
        base: str,
        settings: str,
    ) -> None:
        self._key = f"{runner.git('rev-parse', 'HEAD^{tree}')} {base} {settings}"
        name = job_runner.git("rev-parse", "--git-path", "rsd-handover-passed.json")
        self._path = job_runner.root / name
        self._names: set[str] = set()
        if self._path.is_file():
            document = json.loads(self._path.read_text(encoding="utf-8"))
            if document.get("key") == self._key:
                self._names = set(document["passed"])

    def holds(self, name: str) -> bool:
        return name in self._names

    def add(self, name: str) -> None:
        self._names.add(name)

    def write(self) -> None:
        self._path.write_text(
            json.dumps({"key": self._key, "passed": sorted(self._names)}), "utf-8"
        )
