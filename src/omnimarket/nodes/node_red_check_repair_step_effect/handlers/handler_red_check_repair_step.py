# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Execute one step of a red check repair on the host that holds the draft's worktree.

Every step is plain code except the code edit and the second reading, which are each
one ``onex`` delegation command. Nothing here marks, merges, arms or reruns.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.handlers.scm.scm_contract_git import LocalCloneContractGit
from omnimarket.models.red_check_repair.model_red_check_observation import (
    ModelRedCheckObservation,
)
from omnimarket.models.red_check_repair.model_red_check_step_command import (
    ModelRedCheckStepCommand,
)
from omnimarket.work_ledger_bus.bus import node_contract

_PATH = re.compile(r"[A-Za-z0-9_./-]+\.py")


class HandlerRedCheckRepairStep:
    """One command in, one observation out."""

    def handle(self, request: ModelRedCheckStepCommand) -> ModelRedCheckObservation:
        if request.step == "read_failure":
            return self._named_test(request, "failure_absent", "failure_read")
        if request.step == "run_test":
            return self._named_test(request, "test_passed", "test_failed")
        if request.step == "pick_files":
            return self._pick_files(request)
        if request.step == "send_code_edit":
            return self._code_edit(request)
        if request.step == "push_draft":
            return self._push(request)
        if request.step == "send_reading":
            return self._reading(request)
        return self._record(request)

    def _seen(self, kind: str, **fields: object) -> ModelRedCheckObservation:
        return ModelRedCheckObservation.model_validate({"kind": kind, **fields})

    def _limit(self, name: str) -> int:
        contract = node_contract("node_red_check_repair_step_effect")
        return int(contract["step_limits"][name])

    def _run(
        self, argv: Sequence[str], cwd: str, limit: str
    ) -> subprocess.CompletedProcess[str]:
        """One command, no shell."""
        return subprocess.run(
            list(argv),
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=self._limit(limit),
            check=False,
        )

    def _checked(self, argv: Sequence[str], cwd: str) -> str:
        done = self._run(argv, cwd, "command_seconds")
        if done.returncode != 0:
            tail = done.stderr[-self._limit("detail_chars") :]
            raise RuntimeError(f"{argv[0]} {argv[1]} exited {done.returncode}: {tail}")
        return done.stdout

    def _named_test(
        self, command: ModelRedCheckStepCommand, green: str, red: str
    ) -> ModelRedCheckObservation:
        run = command.run
        done = self._run(run.test_argv, run.worktree, "test_seconds")
        if done.returncode == 0:
            return self._seen(green)
        output = done.stdout + done.stderr
        return self._seen(red, detail=output[-self._limit("detail_chars") :])

    def _pick_files(
        self, command: ModelRedCheckStepCommand
    ) -> ModelRedCheckObservation:
        """The tracked Python files the failure names: sources writable, tests read."""
        run = command.run
        tracked = set(
            self._checked(("git", "ls-files", "*.py"), run.worktree).splitlines()
        )
        root = f"{run.worktree.rstrip('/')}/"
        text = " ".join(run.test_argv) + " " + command.state.failure
        named = [name.removeprefix(root) for name in _PATH.findall(text)]
        found = [name for name in dict.fromkeys(named) if name in tracked]
        tests = tuple(n for n in found if n.startswith("tests/") or "/tests/" in n)
        sources = tuple(n for n in found if n not in tests)
        if not sources:
            return self._seen(
                "no_files", detail="the failure names no tracked source file"
            )
        return self._seen("files_picked", writable=sources, context=tests)

    def _code_edit(self, command: ModelRedCheckStepCommand) -> ModelRedCheckObservation:
        """One code-edit run pinned to the try's route; each turn is receipted."""
        request = command.code_edit
        if request is None:
            raise ValueError("a code edit step needs its delegation request")
        backend = command.state.next_backend_id
        folder = Path(command.run.state_root)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{request.correlation_id}.request.json"
        path.write_text(request.model_dump_json(), encoding="utf-8")
        argv: tuple[str, ...] = ("onex", "code-edit", "run", "--request", str(path))
        argv += ("--backend-id", backend, "--state-root", str(folder))
        done = self._run(argv, request.workspace_root, "edit_seconds")
        tail = done.stderr[-self._limit("detail_chars") :]
        if "cannot pin turns" in done.stderr:
            return self._seen("route_missing", backend_id=backend, detail=tail)
        lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
        if not lines:
            raise RuntimeError(f"code-edit printed no result: {tail}")
        result = json.loads(lines[-1])
        changed = tuple(result.get("changed_paths") or ())
        return self._seen(
            "edit_applied" if changed else "edit_failed",
            backend_id=backend,
            changed_paths=changed,
            detail=f"code-edit status {result.get('status')}",
        )

    def _push(self, command: ModelRedCheckStepCommand) -> ModelRedCheckObservation:
        """Commit the edited paths with every hook and push to the draft's branch."""
        run = command.run
        contract = node_contract("node_red_check_repair_step_effect")
        if run.branch in contract["refused_push_branches"]:
            return self._seen("push_failed", detail=f"{run.branch} is not a draft")
        message = f"fix({run.ticket}): repair the red check {run.check_name}"
        try:
            paths = command.state.changed_paths
            self._checked(("git", "add", "--", *paths), run.worktree)
            self._checked(("git", "commit", "-m", message), run.worktree)
            limit = self._limit("command_seconds")
            git = LocalCloneContractGit(
                Path(run.worktree).parent,
                read_timeout_s=limit,
                commit_timeout_s=limit,
                push_timeout_s=limit,
            )
            outcome, detail = git.push(Path(run.worktree), run.branch, len(paths))
            if outcome != "healed":
                return self._seen("push_failed", detail=detail)
            head = self._checked(("git", "rev-parse", "HEAD"), run.worktree).strip()
        except RuntimeError as exc:
            return self._seen("push_failed", detail=str(exc))
        return self._seen("pushed", head_sha=head)

    def _reading(self, command: ModelRedCheckStepCommand) -> ModelRedCheckObservation:
        """One delegated reading of the pushed commit; only ACCEPT accepts."""
        request, run = command.reading, command.run
        if request is None:
            raise ValueError("a reading step needs its delegation request")
        diff = self._checked(("git", "show", command.state.head_sha), run.worktree)
        prompt = f"{request.prompt}\n\n{diff[: self._limit('diff_chars')]}"
        argv: tuple[str, ...] = ("onex", "delegate", prompt)
        argv += ("--task-type", request.task_type, "--bus", "kafka")
        argv += ("--lane", "dev", "--locus", "deployed-lane")
        argv += ("--state-root", run.state_root, "--ticket", run.ticket)
        argv += ("--caller-lane", run.caller_lane)
        answer = self._checked(argv, run.worktree).strip()
        first = answer.splitlines()[0].strip() if answer else ""
        kind = "reading_accepted" if first == "ACCEPT" else "reading_refused"
        return self._seen(kind, detail=answer[: self._limit("detail_chars")])

    def _record(self, command: ModelRedCheckStepCommand) -> ModelRedCheckObservation:
        folder = Path(command.run.state_root)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{command.run.run_id}.outcome.json"
        path.write_text(command.state.model_dump_json(), encoding="utf-8")
        return self._seen("recorded", detail=str(path))


__all__ = ["HandlerRedCheckRepairStep"]
