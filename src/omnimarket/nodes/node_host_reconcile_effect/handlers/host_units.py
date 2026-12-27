# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every unit of the registry units contract, compared on every lab host (OMN-28581).

A merged change to a host unit is installed by nobody unless something looks. The host the
contract's ``sweeping_role`` names asks each lab host to compare each contract unit's installed
files with what the registry units installer renders (the installer's own status), reports each
difference to an inbox as a ledger MSG, and installs a stale unit through that installer only when
the contract lets it be restarted by itself. A host that does not answer, or answers from another
contract, is unread and never equal.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.host_installer_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from omnimarket.models.model_host_units_sweep import (
    ModelHostUnitRow,
    ModelHostUnitsPolicy,
    ModelHostUnitsRead,
    ModelHostUnitsReport,
    ModelHostUnitsTarget,
)

from . import pinned_trees as trees

_INSTALLER_PACKAGE = "omnimarket.nodes.node_host_installer_registry_units"
_MODULE = "omnimarket.nodes.node_host_reconcile_effect.runtime_host_units"
# The installer's status lines that say the installed unit is not what the merged tree renders.
_DIFFERS = (
    "UNIT DIFFERS FROM RENDER",
    "RETIRED DROP-IN PRESENT",
    "DROP-IN SYNCS AN ENVIRONMENT",
)
_NOT_COMPARED = "UNIT TEXT NOT COMPARED"
_IN_SYNC = "UNIT TEXT IN SYNC"

Installer = Callable[[ModelRegistryUnitsRequest], ModelRegistryUnitsResult]
Runner = Callable[[Sequence[str], int], "subprocess.CompletedProcess[str]"]


def contract_text() -> str:
    return (
        resources.files(_INSTALLER_PACKAGE)
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )


def contract_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_policy(text: str) -> tuple[ModelHostUnitsPolicy, dict[str, dict[str, Any]]]:
    contract = yaml.safe_load(text)
    policy = ModelHostUnitsPolicy.model_validate(contract["host_units_reconcile"])
    return policy, contract["units"]


def _record(root: Path, unit: str) -> Path | None:
    return next(
        iter(sorted((root / ".onex_state").glob(f"*/{unit}.installed.json"))), None
    )


def _held_back(
    root: Path, unit: str, spec: Mapping[str, Any], policy: ModelHostUnitsPolicy
) -> str:
    """Why a stale unit must not be installed by the reconcile; empty when it may be."""
    if unit in policy.protected:
        return "carries other work"
    if spec.get("kind") not in policy.installable_kinds:
        return f"kind {spec.get('kind')} is not installed by the reconcile"
    record = _record(root, unit)
    if record is None:
        return "no install record"
    try:
        data = yaml.safe_load(record.read_text(encoding="utf-8"))
        if data.get("held"):
            return "held by an operator"
        if not data.get("project_is_canonical", False):
            return "installed from another tree (the pinned tree pass owns it)"
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        return "unreadable install record"
    return ""


def _unit_files(home: Path, label: str) -> bool:
    units = home / ".config/systemd/user"
    return any(
        path.is_file()
        for path in (
            units / f"{label}.service",
            units / f"{label}.timer",
            home / "Library/LaunchAgents" / f"{label}.plist",
        )
    )


def _status_request(root: Path, home: Path, unit: str) -> ModelRegistryUnitsRequest:
    request = trees.rerender_request(root, unit, str(home))
    return ModelRegistryUnitsRequest.model_validate(
        {**request.model_dump(), "mode": "status"}
    )


def read_units(
    root: Path,
    home: Path,
    text: str,
    installer: Installer,
    platform_view: Callable[[dict[str, Any]], dict[str, Any]],
    platform: str,
) -> ModelHostUnitsRead:
    """Compare each contract unit on this host; ``platform`` is ``linux`` or ``darwin``."""
    policy, units = load_policy(text)
    scheduler = "systemd" if platform == "linux" else "launchd"
    rows: list[ModelHostUnitRow] = []
    for unit, declared in units.items():
        spec = platform_view(declared)
        if spec.get("platform") not in (scheduler, "any"):
            rows.append(ModelHostUnitRow(unit=unit, state="not_applicable"))
            continue
        if not _unit_files(home, str(spec.get("label") or unit)):
            rows.append(ModelHostUnitRow(unit=unit, state="not_installed"))
            continue
        try:
            done = installer(_status_request(root, home, unit))
        except (OSError, ValueError) as exc:
            rows.append(
                ModelHostUnitRow(unit=unit, state="unread", detail=str(exc)[:200])
            )
            continue
        lines = done.stdout.splitlines()
        if any(line.startswith(_DIFFERS) for line in lines):
            why = _held_back(root, unit, spec, policy)
            rows.append(
                ModelHostUnitRow(
                    unit=unit, state="differs", detail=why, installable=not why
                )
            )
        elif any(line.startswith(_IN_SYNC) for line in lines) and not any(
            line.startswith(_NOT_COMPARED) for line in lines
        ):
            rows.append(ModelHostUnitRow(unit=unit, state="in_sync"))
        else:
            reason = next(
                (line for line in lines if line.startswith(_NOT_COMPARED)),
                done.stderr or "the installer's status compares no text for this unit",
            )
            rows.append(
                ModelHostUnitRow(unit=unit, state="unread", detail=reason[:200])
            )
    return ModelHostUnitsRead(contract_digest=contract_digest(text), rows=tuple(rows))


def install_unit(
    root: Path, home: Path, unit: str, text: str, installer: Installer
) -> ModelRegistryUnitsResult:
    """Install one stale unit through the declared installer; refused unless the contract lets it restart alone."""
    policy, units = load_policy(text)
    why = (
        _held_back(root, unit, units[unit], policy)
        if unit in units
        else "not a unit of the registry units contract"
    )
    if why:
        return ModelRegistryUnitsResult(
            unit=unit,
            mode="install",
            status="failure",
            exit_code=2,
            stderr=f"REFUSED: {unit}: {why}",
        )
    return installer(trees.rerender_request(root, unit, str(home)))


def is_this_host(target: ModelHostUnitsTarget, names: Sequence[str]) -> bool:
    return any(
        name and (name in target.names or name.split(".")[0] in target.names)
        for name in names
    )


def remote_script(
    roots: Sequence[str], policy: ModelHostUnitsPolicy, verb: Sequence[str]
) -> str:
    """The shell line that runs ``<verb>`` in the first registry root that exists there."""
    names = " ".join(
        '"{}"'.format("$HOME" + r[1:] if r.startswith("~") else r) for r in roots
    )
    words = shlex.join(verb)
    return (
        f'PATH="{policy.remote_path_prefix}:$PATH"; for d in {names}; do '
        'if [ -d "$d/omnimarket" ]; then cd "$d/omnimarket" && '
        f'exec uv run --frozen --no-sync python -m {_MODULE} {words} --omni-home "$d"; fi; done; '
        'echo "no registry root" >&2; exit 66'
    )


class HostUnitsSweep:
    """One pass over the lab hosts. ``run`` executes one argv with a time limit; nothing else is touched."""

    def __init__(
        self,
        *,
        text: str,
        root: Path,
        run: Runner,
        local_command: Sequence[str],
        local_names: Sequence[str],
        roots: Sequence[str],
    ) -> None:
        self.text = text
        self.policy, self.units = load_policy(text)
        self.root = root
        self.run = run
        self.local_command = list(local_command)
        self.local_names = list(local_names)
        self.roots = list(roots)

    def _call(
        self, row: ModelHostUnitsTarget, verb: Sequence[str], limit: int
    ) -> subprocess.CompletedProcess[str]:
        if is_this_host(row, self.local_names):
            return self.run(
                [*self.local_command, *verb, "--omni-home", str(self.root)],
                limit,
            )
        script = remote_script(self.roots, self.policy, verb)
        done = subprocess.CompletedProcess([], 255, "", "no ssh route")
        for route in row.routes:
            done = self.run([*route, script], limit)
            # 255 is ssh's own failure: the next declared destination is tried.
            if done.returncode != 255:
                break
        return done

    def _read(self, row: ModelHostUnitsTarget) -> ModelHostUnitsRead | str:
        try:
            done = self._call(row, ["read"], self.policy.read_timeout_s)
            lines = done.stdout.strip().splitlines()
            if done.returncode or not lines:
                return f"read exited {done.returncode}: {done.stderr.strip()[-160:]}"
            return ModelHostUnitsRead.model_validate_json(lines[-1])
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return f"{type(exc).__name__}: {str(exc)[:160]}"

    def host(self, row: ModelHostUnitsTarget, *, repair: bool) -> ModelHostUnitsReport:
        declared = len(self.units)
        read = self._read(row)
        if isinstance(read, str):
            return ModelHostUnitsReport(
                host=row.name,
                declared=declared,
                compared=0,
                unread=tuple(self.units),
                unread_reason=read,
            )
        rows = {r.unit: r for r in read.rows if r.unit in self.units}
        same = read.contract_digest == contract_digest(self.text)
        differs: list[str] = []
        installed: list[str] = []
        failed: list[str] = []
        only: list[str] = []
        unread: list[str] = []
        for unit in self.units:
            seen = rows.get(unit)
            if seen is None or seen.state == "unread":
                unread.append(unit)
            elif seen.state == "differs":
                differs.append(unit)
                # Both sides must allow it: the host's row and this contract's set.
                if not (same and seen.installable) or unit in self.policy.protected:
                    only.append(unit)
                elif repair:
                    (installed if self._install(row, unit) else failed).append(unit)
            elif not same:
                unread.append(unit)
        return ModelHostUnitsReport(
            host=row.name,
            declared=declared,
            compared=declared - len(unread),
            differs=tuple(differs),
            installed=tuple(installed),
            install_failed=tuple(failed),
            reported_only=tuple(only),
            unread=tuple(unread),
            unread_reason=""
            if same
            else "the host's registry units contract is not this one",
        )

    def _install(self, row: ModelHostUnitsTarget, unit: str) -> bool:
        try:
            done = self._call(row, ["install", unit], self.policy.install_timeout_s)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return done.returncode == 0

    def sweep(
        self, targets: Sequence[ModelHostUnitsTarget], *, repair: bool
    ) -> list[ModelHostUnitsReport]:
        return [self.host(row, repair=repair) for row in targets]


def message_row(report: ModelHostUnitsReport, *, to: str, at: datetime) -> str:
    """The one ledger MSG of a host with a difference or an unread unit."""

    def names(values: Sequence[str]) -> str:
        return ",".join(values) or "none"

    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    reason = " ".join(report.unread_reason.replace("|", "/").split()) or "none"
    # An id ends in its row's from= and names one row, so each swept host sends under its own name.
    sender = "onex-host-reconcile-" + re.sub(r"[^A-Za-z0-9_.:-]", "-", report.host)
    return (
        f"{stamp} | MSG | from={sender} | to={to}"
        f" | id={stamp}-{sender} | ticket=OMN-28581 | host={report.host}"
        f" | units_declared={report.declared} | units_compared={report.compared}"
        f" | differs={names(report.differs)} | installed={names(report.installed)}"
        f" | install_failed={names(report.install_failed)} | reported_only={names(report.reported_only)}"
        f" | unread={names(report.unread)} | unread_reason={reason}"
        f" | Host unit comparison for {report.host}: {len(report.differs)} differ,"
        f" {len(report.unread)} unread (unread is not equal)."
    )


def run_bounded(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=limit, check=False
    )


__all__ = [
    "HostUnitsSweep",
    "contract_digest",
    "contract_text",
    "install_unit",
    "is_this_host",
    "load_policy",
    "message_row",
    "read_units",
    "remote_script",
    "run_bounded",
]
