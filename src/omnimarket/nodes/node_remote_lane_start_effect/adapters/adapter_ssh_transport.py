# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ssh lane-host transport: each operation is one shell command run on the host over the overlay's ssh argv.

``ssh_argv`` carries ``{target}`` and ``{command}`` placeholders; a local host (``local``) runs the
command through ``sh -c`` instead. The engine runs in a session of its own (the overlay's ``detach_argv`` prefix, for example ``setsid``) so the
leader that started it is never its process-group leader, and writes its exit code to a file
beside its log; nothing here knows a host name, a path or a limit: all of it arrives in the request
or the constructor.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable, Sequence
from typing import ClassVar

from omnibase_spi.contracts.services import (
    ModelLaneHostRef,
    ModelLanePrepareWorktreeRequest,
    ModelLanePrepareWorktreeResult,
    ModelLaneReadEngineExitRequest,
    ModelLaneReadEngineExitResult,
    ModelLaneReadLogTailRequest,
    ModelLaneReadLogTailResult,
    ModelLaneStartEngineRequest,
    ModelLaneStartEngineResult,
    ModelLaneStopEngineRequest,
    ModelLaneStopEngineResult,
)

type Run = Callable[..., subprocess.CompletedProcess[str]]


class SshLaneHostTransport:
    """Implements ProtocolLaneHostTransport over ssh."""

    synchronous_execution: ClassVar[bool] = True

    def __init__(
        self,
        ssh_argv: Sequence[str],
        run_dir: str,
        *,
        local_argv: Sequence[str],
        detach_argv: Sequence[str],
        run: Run = subprocess.run,
    ) -> None:
        self._ssh_argv = tuple(ssh_argv)
        self._run_dir = run_dir
        self._local_argv = tuple(local_argv)
        self._detach_argv = tuple(detach_argv)
        self._run = run

    def _paths(self, run_id: str) -> tuple[str, str, str, str]:
        base = self._run_dir.format(run_id=run_id)
        return base, f"{base}/engine.log", f"{base}/engine.exit", f"{base}/engine.pid"

    def _argv(self, host: ModelLaneHostRef, command: str) -> list[str]:
        if host.local:
            return [*self._local_argv, command]
        return [
            part.format(target=host.target or host.name, command=command)
            for part in self._ssh_argv
        ]

    def _exec(
        self, host: ModelLaneHostRef, command: str, timeout: float
    ) -> subprocess.CompletedProcess[str]:
        return self._run(
            self._argv(host, command),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def prepare_worktree(
        self, request: ModelLanePrepareWorktreeRequest
    ) -> ModelLanePrepareWorktreeResult:
        base, *_ = self._paths(request.run_id)
        tree = f"{base}/tree"
        probes = " ".join(
            f'"{candidate.replace("{home}", "$HOME")}"'
            for candidate in request.registry_root_candidates
        )
        command = (
            f"for home in {probes}; do "
            f'if [ -d "$home/{shlex.quote(request.repo)}" ]; then break; fi; home=; done; '
            '[ -n "$home" ] || { echo "no registry root" >&2; exit 96; }; '
            f"mkdir -p {shlex.quote(base)} && "
            f'git -C "$home/{shlex.quote(request.repo)}" worktree add --detach '
            f"{shlex.quote(tree)} {shlex.quote(request.sha)} >&2 && "
            'printf "OMNI-HOME %s\\n" "$home"'
        )
        try:
            done = self._exec(request.host, command, request.timeout_seconds)
        except subprocess.TimeoutExpired:
            return ModelLanePrepareWorktreeResult(
                prepared=False, error="prepare timed out"
            )
        if done.returncode != 0:
            return ModelLanePrepareWorktreeResult(
                prepared=False,
                error=f"prepare rc={done.returncode}: {done.stderr.strip()[-300:]}",
            )
        home = next(
            (
                line.split(" ", 1)[1]
                for line in done.stdout.splitlines()
                if line.startswith("OMNI-HOME ")
            ),
            None,
        )
        return ModelLanePrepareWorktreeResult(
            prepared=True, registry_root=home, workdir=tree
        )

    def start_engine_detached(
        self, request: ModelLaneStartEngineRequest
    ) -> ModelLaneStartEngineResult:
        base, log, exit_file, pid_file = self._paths(request.run_id)
        engine = shlex.join(request.engine_argv)
        env = " ".join(f"{k}={shlex.quote(v)}" for k, v in request.environment)
        inner = f"cd {shlex.quote(request.workdir)} && {env} {engine}; echo $? > {shlex.quote(exit_file)}"
        command = (
            f"mkdir -p {shlex.quote(base)} && "
            f"{shlex.join(self._detach_argv)} sh -c {shlex.quote(inner)} > {shlex.quote(log)} 2>&1 < /dev/null & "
            f"echo $! > {shlex.quote(pid_file)}; sleep 1; "
            f'kill -0 "$(cat {shlex.quote(pid_file)})" 2>/dev/null '
            f"|| [ -s {shlex.quote(exit_file)} ] && "
            f'printf "STARTED %s\\n" "$(cat {shlex.quote(pid_file)})"'
        )
        try:
            done = self._exec(request.host, command, request.timeout_seconds)
        except subprocess.TimeoutExpired:
            return ModelLaneStartEngineResult(state="unresolved")
        session = next(
            (
                line.split(" ", 1)[1]
                for line in done.stdout.splitlines()
                if line.startswith("STARTED ")
            ),
            None,
        )
        if done.returncode == 0 and session:
            return ModelLaneStartEngineResult(state="started", session_id=session)
        return ModelLaneStartEngineResult(
            state="failed",
            error=f"start rc={done.returncode}: {done.stderr.strip()[-300:]}",
        )

    def read_engine_exit(
        self, request: ModelLaneReadEngineExitRequest
    ) -> ModelLaneReadEngineExitResult:
        _, _, exit_file, _ = self._paths(request.run_id)
        done = self._exec(
            request.host, f"cat {shlex.quote(exit_file)} 2>/dev/null; true", 60
        )
        text = done.stdout.strip()
        if text.lstrip("-").isdigit():
            return ModelLaneReadEngineExitResult(running=False, exit_code=int(text))
        return ModelLaneReadEngineExitResult(running=True)

    def stop_engine(
        self, request: ModelLaneStopEngineRequest
    ) -> ModelLaneStopEngineResult:
        *_, pid_file = self._paths(request.run_id)
        grace = max(1, int(request.grace_seconds))
        command = (
            f"pid=$(cat {shlex.quote(pid_file)} 2>/dev/null); "
            '[ -n "$pid" ] || { echo CONFIRMED; exit 0; }; '
            'kill -TERM -- "-$pid" 2>/dev/null; '
            f'for i in $(seq 1 {grace}); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done; '
            'kill -0 "$pid" 2>/dev/null && { kill -KILL -- "-$pid" 2>/dev/null; sleep 1; }; '
            'kill -0 "$pid" 2>/dev/null && echo SURVIVOR || echo CONFIRMED'
        )
        try:
            done = self._exec(request.host, command, request.grace_seconds + 30)
        except subprocess.TimeoutExpired:
            return ModelLaneStopEngineResult(confirmed=False, detail="stop timed out")
        confirmed = "CONFIRMED" in done.stdout.split()
        return ModelLaneStopEngineResult(
            confirmed=confirmed,
            detail="" if confirmed else (done.stdout + done.stderr).strip()[-200:],
        )

    def read_log_tail(
        self, request: ModelLaneReadLogTailRequest
    ) -> ModelLaneReadLogTailResult:
        _, log, _, _ = self._paths(request.run_id)
        done = self._exec(
            request.host,
            f"tail -c +{request.offset + 1} {shlex.quote(log)} 2>/dev/null; true",
            60,
        )
        text = done.stdout
        complete = text[: text.rfind("\n") + 1]
        return ModelLaneReadLogTailResult(
            lines=tuple(complete.splitlines()),
            next_offset=request.offset + len(complete.encode("utf-8")),
        )
