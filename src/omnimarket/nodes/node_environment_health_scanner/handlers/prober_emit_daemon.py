"""Emit daemon health prober.

Checks:
1. Unix socket exists at ONEX_EMIT_DAEMON_SOCKET (default: /tmp/onex_emit.sock)
2. Log directory contains recent emit activity
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.runtime_paths import runtime_path
from omnimarket.nodes.node_environment_health_scanner.handlers.handler_environment_health_scanner import (
    EnumHealthFindingSeverity,
    EnumSubsystem,
    ModelHealthFinding,
    ModelSubsystemResult,
    aggregate_status,
)
from omnimarket.nodes.node_platform_readiness.handlers.handler_platform_readiness import (
    EnumReadinessStatus,
)

_DEFAULT_SOCKET = os.environ.get(  # contract-config-ok: config
    "ONEX_EMIT_DAEMON_SOCKET", runtime_path("emit_daemon.health_probe_socket_path")
)
_STALE_THRESHOLD_SECONDS = 3600  # last publish >1h ago = WARN


def probe_emit_daemon(
    socket_path: str = _DEFAULT_SOCKET,
    log_dir: str | None = None,
    ssh_target: str | None = None,
) -> ModelSubsystemResult:
    if ssh_target:
        return ModelSubsystemResult(
            subsystem=EnumSubsystem.EMIT_DAEMON,
            status=EnumReadinessStatus.WARN,
            check_count=0,
            findings=[
                ModelHealthFinding(
                    subsystem=EnumSubsystem.EMIT_DAEMON,
                    severity=EnumHealthFindingSeverity.WARN,
                    subject="not_checked",
                    message=f"Emit daemon not checked on remote host {ssh_target}",
                    evidence=ssh_target,
                )
            ],
            evidence_source=ssh_target,
        )
    findings: list[ModelHealthFinding] = []

    # Check 1: socket exists as a socket (not a directory or regular file)
    if not Path(socket_path).is_socket():
        findings.append(
            ModelHealthFinding(
                subsystem=EnumSubsystem.EMIT_DAEMON,
                severity=EnumHealthFindingSeverity.FAIL,
                subject="socket",
                message=f"Emit daemon socket not found: {socket_path}",
                evidence=f"Path.is_socket() returned False for {socket_path}",
            )
        )

    # Check 2: log directory has recent activity
    if log_dir:
        latest = max(
            Path(log_dir).glob("emit*.log"), key=os.path.getmtime, default=None
        )
        if not latest:
            findings.append(
                ModelHealthFinding(
                    subsystem=EnumSubsystem.EMIT_DAEMON,
                    severity=EnumHealthFindingSeverity.WARN,
                    subject="logs",
                    message=f"No emit logs found in {log_dir}",
                    evidence=f"glob('emit*.log') returned empty in {log_dir}",
                )
            )
        else:
            age = datetime.now(UTC).timestamp() - os.path.getmtime(latest)
            if age > _STALE_THRESHOLD_SECONDS:
                findings.append(
                    ModelHealthFinding(
                        subsystem=EnumSubsystem.EMIT_DAEMON,
                        severity=EnumHealthFindingSeverity.WARN,
                        subject="logs",
                        message=f"Emit log last modified {age / 3600:.1f}h ago (threshold: {_STALE_THRESHOLD_SECONDS / 3600:.0f}h)",
                        evidence=str(latest),
                    )
                )

    return ModelSubsystemResult(
        subsystem=EnumSubsystem.EMIT_DAEMON,
        status=aggregate_status(findings),
        check_count=2 if log_dir else 1,
        findings=findings,
        evidence_source=socket_path,
    )
