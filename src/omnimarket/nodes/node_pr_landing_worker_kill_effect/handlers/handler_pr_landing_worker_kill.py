# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler for the landing worker kill effect node (OMN-27681)."""

from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from omnimarket.nodes.node_pr_landing_worker_kill_effect.models.model_worker_kill import (
    ModelProcessEntry,
    ModelWorkerKillLease,
    ModelWorkerKillRequest,
    ModelWorkerKillResult,
    ModelWorkerKillRow,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


@runtime_checkable
class ProtocolHostProcessTable(Protocol):
    """Protocol for the host process table."""

    def hostname(self) -> str: ...
    def own_pid(self) -> int: ...
    def own_pgid(self) -> int: ...
    def read(self) -> list[ModelProcessEntry] | None: ...
    def group_alive(self, pgid: int) -> bool: ...
    def send(self, target: int, sig: int) -> None: ...
    def sleep(self, seconds: float) -> None: ...


# A Protocol is the container's service key; it is never instantiated here.
PROCESS_TABLE_PROTOCOL: type[Any] = ProtocolHostProcessTable


class LocalHostProcessTable:
    """Local host process table implementation."""

    def hostname(self) -> str:
        return socket.gethostname()

    def own_pid(self) -> int:
        return os.getpid()

    def own_pgid(self) -> int:
        return os.getpgid(os.getpid())

    def read(self) -> list[ModelProcessEntry] | None:
        if sys.platform == "linux":
            return self._read_linux()
        return self._read_ps()

    def _read_linux(self) -> list[ModelProcessEntry] | None:
        try:
            proc_entries = os.listdir("/proc")
        except OSError:
            return None

        entries: list[ModelProcessEntry] = []
        for entry in proc_entries:
            if not entry.isdigit():
                continue
            pid = int(entry)
            try:
                stat_content = Path(f"/proc/{pid}/stat").read_text()
                # Fields after the last ')': state, ppid, pgrp
                idx = stat_content.rfind(")")
                if idx == -1:
                    continue
                fields = stat_content[idx + 1 :].split()
                if len(fields) < 3:
                    continue
                stat = fields[0]
                ppid = int(fields[1])
                pgid = int(fields[2])

                tags: set[str] = set()
                try:
                    environ_content = Path(f"/proc/{pid}/environ").read_bytes()
                    for item in environ_content.split(b"\x00"):
                        if item.startswith(b"LANDING_WORKER_TAG="):
                            tags.add(
                                item.decode("utf-8", errors="replace").split("=", 1)[1]
                            )
                except OSError:
                    pass

                entries.append(
                    ModelProcessEntry(
                        pid=pid,
                        ppid=ppid,
                        pgid=pgid,
                        stat=stat,
                        tags=frozenset(tags),
                    )
                )
            except OSError:
                continue
        return entries

    def _read_ps(self) -> list[ModelProcessEntry] | None:
        try:
            result = subprocess.run(
                ["ps", "-E", "-ww", "-axo", "pid=,ppid=,pgid=,stat=,command="],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode != 0:
                return None

            entries: list[ModelProcessEntry] = []
            for line in result.stdout.splitlines():
                parts = line.split(None, 4)
                if len(parts) < 4:
                    continue
                try:
                    pid = int(parts[0])
                    ppid = int(parts[1])
                    pgid = int(parts[2])
                    stat = parts[3]
                    command = parts[4] if len(parts) > 4 else ""

                    tags: set[str] = set()
                    for match in re.finditer(
                        r"(?:^|\s)LANDING_WORKER_TAG=([^\s]+)", command
                    ):
                        tags.add(match.group(1))

                    entries.append(
                        ModelProcessEntry(
                            pid=pid,
                            ppid=ppid,
                            pgid=pgid,
                            stat=stat,
                            tags=frozenset(tags),
                        )
                    )
                except (ValueError, IndexError):
                    continue
            return entries
        except OSError:
            return None

    def group_alive(self, pgid: int) -> bool:
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True

    def send(self, target: int, sig: int) -> None:
        try:
            if target < 0:
                os.killpg(-target, sig)
            else:
                os.kill(target, sig)
        except ProcessLookupError:
            pass

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class HandlerPrLandingWorkerKill:
    """Kill the named workers and stray tagged processes on the host that started them.

    The process table comes from the container; a container that registers none gets the table of this host.
    """

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def process_table(self) -> ProtocolHostProcessTable:
        registered: ProtocolHostProcessTable | None = (
            self._container.get_service_optional(PROCESS_TABLE_PROTOCOL)
        )
        return registered if registered is not None else LocalHostProcessTable()

    def handle(self, request: ModelWorkerKillRequest) -> ModelWorkerKillResult:
        hostname = self.process_table.hostname()

        if request.worker_host != hostname:
            refused = f"wrong-host: workers started on {request.worker_host}, this is {hostname}"
            rows = [
                ModelWorkerKillRow(
                    kind="kill_worker",
                    outcome="error",
                    detail=refused,
                    subject=kill.subject,
                    head_sha=kill.head_sha,
                    lease_id=kill.lease_id,
                )
                for kill in request.kills
            ]
            return ModelWorkerKillResult(
                correlation_id=request.correlation_id,
                rows=tuple(rows),
                refused=refused,
            )

        table = self.process_table.read()
        rows = []

        for kill in request.kills:
            if kill.lease is None:
                rows.append(
                    ModelWorkerKillRow(
                        kind="kill_worker",
                        outcome="no-lease-file",
                        subject=kill.subject,
                        head_sha=kill.head_sha,
                        lease_id=kill.lease_id,
                    )
                )
                continue

            try:
                detail = self._kill_sequence(kill.lease, table, request.term_wait_s)
                rows.append(
                    ModelWorkerKillRow(
                        kind="kill_worker",
                        outcome="killed",
                        detail=detail,
                        subject=kill.subject,
                        head_sha=kill.head_sha,
                        lease_id=kill.lease_id,
                    )
                )
            except Exception as exc:
                detail = f"{type(exc).__name__}: {exc}"[:200]
                rows.append(
                    ModelWorkerKillRow(
                        kind="kill_worker",
                        outcome="error",
                        detail=detail,
                        subject=kill.subject,
                        head_sha=kill.head_sha,
                        lease_id=kill.lease_id,
                    )
                )

        if request.state_id and request.known_tags is not None and table is not None:
            stray_rows = self._sweep_strays(request, table)
            rows.extend(stray_rows)

        return ModelWorkerKillResult(
            correlation_id=request.correlation_id,
            rows=tuple(rows),
        )

    def _kill_sequence(
        self,
        lease: ModelWorkerKillLease,
        table: list[ModelProcessEntry] | None,
        term_wait_s: float,
    ) -> str:
        """TERM the group and every attributable process, wait, then KILL what survived."""
        host = self.process_table
        pgid = lease.pgid
        group = pgid if pgid is not None and pgid > 1 and pgid != host.own_pgid() else 0
        termed: list[int] = []
        killed: list[int] = []

        def _send(target: int, sig: int, sent: list[int]) -> None:
            sent.append(target)
            host.send(target, sig)

        if group:
            _send(-group, signal.SIGTERM, termed)
        if table is not None:
            for pid in self._targets(lease, table):
                _send(pid, signal.SIGTERM, termed)

        current = table
        elapsed = 0.0
        while True:
            current = host.read()
            if current is not None and not any(self._probe(lease, current)):
                return f"termed={len(termed)} killed=0"
            if elapsed >= term_wait_s:
                break
            delay = min(0.25, term_wait_s - elapsed)
            if delay <= 0:
                break
            host.sleep(delay)
            elapsed += delay

        if group and (current is None or self._probe(lease, current)[0]):
            _send(-group, signal.SIGKILL, killed)
        if current is not None:
            for pid in self._targets(lease, current):
                _send(pid, signal.SIGKILL, killed)
        return f"termed={len(termed)} killed={len(killed)}"

    def _sweep_strays(
        self,
        request: ModelWorkerKillRequest,
        table: list[ModelProcessEntry],
    ) -> list[ModelWorkerKillRow]:
        rows: list[ModelWorkerKillRow] = []
        state_id = request.state_id
        known_tags = request.known_tags

        if known_tags is None:
            return rows

        for proc in table:
            if proc.stat.startswith("Z"):
                continue

            has_unknown_tag = False
            has_state_tag = False

            for tag in proc.tags:
                if tag.startswith("landing-lease-") and tag not in known_tags:
                    has_unknown_tag = True
                if f"-s{state_id}x" in tag:
                    has_state_tag = True

            if has_unknown_tag and has_state_tag:
                lease = ModelWorkerKillLease(
                    pid=proc.pid,
                    pgid=proc.pgid,
                    tag=sorted(proc.tags)[0] if proc.tags else "",
                )

                try:
                    detail = self._kill_sequence(
                        lease, table, request.stray_term_wait_s
                    )
                    rows.append(
                        ModelWorkerKillRow(
                            kind="kill_stray",
                            outcome="killed",
                            detail=detail,
                            pid=proc.pid,
                        )
                    )
                except Exception as exc:
                    detail = f"{type(exc).__name__}: {exc}"[:200]
                    rows.append(
                        ModelWorkerKillRow(
                            kind="kill_stray",
                            outcome="error",
                            detail=detail,
                            pid=proc.pid,
                        )
                    )

        return rows

    def _roots(
        self, lease: ModelWorkerKillLease, table: list[ModelProcessEntry]
    ) -> set[int]:
        roots: set[int] = set()

        for proc in table:
            if lease.tag and lease.tag in proc.tags:
                roots.add(proc.pid)

        if lease.pid is not None:
            for proc in table:
                if proc.pid == lease.pid:
                    if (lease.tag and lease.tag in proc.tags) or (
                        lease.pgid is not None and proc.pgid == lease.pgid
                    ):
                        roots.add(proc.pid)
                    break

        return roots

    def _descends_from(
        self, pid: int, roots: set[int], table: list[ModelProcessEntry]
    ) -> bool:
        proc_map = {p.pid: p for p in table}
        entry = proc_map.get(pid)
        current = entry.ppid if entry is not None else 0
        hops = 0

        while hops < 64:
            if current <= 1:
                return False
            if current in roots:
                return True
            if current not in proc_map:
                return False
            current = proc_map[current].ppid
            hops += 1

        return False

    def _targets(
        self, lease: ModelWorkerKillLease, table: list[ModelProcessEntry]
    ) -> list[int]:
        own_pid = self.process_table.own_pid()
        own_pgid = self.process_table.own_pgid()
        roots = self._roots(lease, table)

        targets: set[int] = set()

        for proc in table:
            if proc.pid <= 1:
                continue
            if proc.pid == own_pid:
                continue
            if proc.pgid == own_pgid:
                continue
            if proc.stat.startswith("Z"):
                continue

            should_include = False

            if lease.pgid is not None and lease.pgid > 0 and proc.pgid == lease.pgid:
                should_include = True

            if lease.tag and lease.tag in proc.tags:
                should_include = True

            if roots and self._descends_from(proc.pid, roots, table):
                should_include = True

            if should_include:
                targets.add(proc.pid)

        return sorted(targets)

    def _probe(
        self, lease: ModelWorkerKillLease, current: list[ModelProcessEntry]
    ) -> tuple[bool, bool]:
        group_flag = False
        if (
            lease.pgid is not None
            and lease.pgid > 0
            and self.process_table.group_alive(lease.pgid)
        ):
            for proc in current:
                if proc.pgid == lease.pgid and not proc.stat.startswith("Z"):
                    group_flag = True
                    break

        tagged_flag = False
        if lease.tag:
            roots = self._roots(lease, current)
            for proc in current:
                if proc.stat.startswith("Z"):
                    continue
                if lease.tag in proc.tags:
                    tagged_flag = True
                    break
                if roots and self._descends_from(proc.pid, roots, current):
                    tagged_flag = True
                    break

        return (group_flag, tagged_flag)
