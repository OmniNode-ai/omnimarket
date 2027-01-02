# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host-local reconciliation effects around the existing repair delegates.

All content verdicts, remedies and floor eligibility come from the evaluator.
The verifier script still owns health, refusal ownership, observation and floor I/O.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import replace
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from types import FrameType
from typing import IO, Any, Literal, cast

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.flock_wait import wait_for_flock
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_or_lane_store,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.handlers.repository_retirement_policy import load_retirement_policy
from omnimarket.handlers.rules_overlay_root_declared import (
    OVERLAYS_REPO,
    OverlayRootRefusedError,
    declared_overlay_root,
)
from omnimarket.models.host_installer_registry_units import (
    ModelRegistryUnitsRequest,
    ModelRegistryUnitsResult,
)
from omnimarket.models.model_clone_lock_policy import ModelCloneLockPolicy
from omnimarket.models.model_host_reconcile import (
    ModelGatePurityFact,
    ModelGuardFact,
    ModelHostReconcileCommand,
    ModelHostReconcileDecisions,
    ModelHostReconcileEvaluateRequest,
    ModelHostReconcileRunResult,
    ModelHostReconcileSlackCommand,
    ModelPathShadowFact,
    ModelPinnedTreeRow,
    ModelSurfaceDecision,
    ModelSurfaceFact,
    ModelSurfaceIndeterminateFact,
    ModelSurfaceMovementFact,
    ModelSurfaceUncoveredFact,
    ModelSurfaceUnhealthyFact,
)
from omnimarket.models.model_host_units_sweep import (
    ModelHostUnitFailure,
    ModelHostUnitRow,
    ModelHostUnitsPolicy,
    ModelHostUnitsRead,
    ModelHostUnitsReport,
    ModelHostUnitsRowTable,
    ModelHostUnitsTarget,
)
from omnimarket.models.overlay_documents.model_host_units_reach_overlay import (
    ModelHostUnitsReachOverlay,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.required_inputs import (
    units_missing_inputs,
)
from omnimarket.nodes.node_host_reconcile_effect.protocols import (
    ProtocolHostReconcileEvaluator,
    ProtocolHostReconcileEventPublisher,
)

from . import pinned_trees as trees
from .adapter_holder import (
    ReconcileStopError,
    _live,
    _signal_holder,
    confirm_reconcile_holder,
    read_holder,
    terminate_holder,
)
from .adapter_schedule_cli import host_unit_targets
from .clone_lock_state import describe_lock_line, load_clone_lock_policy
from .reconcile_failure_alarm import (
    append_friction,
    failure_alert_text,
    failure_friction_row,
)
from .retired_repositories import retired_repository_findings
from .venv_build_lock_facts import venv_build_lock_fact
from .venv_floor_facts import venv_floor_fact

_INSTALLER_MODULE = "omnimarket.nodes.node_host_installer_registry_units"
_UNITS_MODULE = "omnimarket.nodes.node_host_reconcile_effect.runtime_host_units"

# What creating or reclaiming the lock raises on a root mounted read-only or
# denied to the caller.
_UNWRITABLE_ROOT_ERRNOS = frozenset({errno.EROFS, errno.EACCES, errno.EPERM})


_INSTALLER_PACKAGE = "omnimarket.nodes.node_host_installer_registry_units"
# The installer's status lines that say the installed unit is not what the merged tree renders.
_DIFFERS = (
    "UNIT DIFFERS FROM RENDER",
    "RETIRED DROP-IN PRESENT",
    "DROP-IN SYNCS AN ENVIRONMENT",
)
_NOT_COMPARED = "UNIT TEXT NOT COMPARED"
_IN_SYNC = "UNIT TEXT IN SYNC"
# The stored setting that names the hosts the sweep may install on (OMN-28581).
REACH_OVERLAY = "host_units_reach"
_ALARM_STATE = ".onex_state/host-units-sweep/install-alarms.json"
_UNFILLED = re.compile(r"\{([a-z_]+)\}")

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
    root: Path,
    unit: str,
    spec: Mapping[str, Any],
    policy: ModelHostUnitsPolicy,
    *,
    absent: bool = False,
) -> str:
    """Why a stale or absent unit must not be installed by the reconcile; empty when it may be.

    An ``absent`` unit that declares ``hosts`` needs no earlier install record.
    """
    if unit in policy.protected:
        return "carries other work"
    if spec.get("kind") not in policy.installable_kinds:
        return f"kind {spec.get('kind')} is not installed by the reconcile"
    record = _record(root, unit)
    if record is None:
        return "" if absent and spec.get("hosts") else "no install record"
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


def read_reach(
    environ: Mapping[str, str] | None = None, *, store: Any = None
) -> tuple[frozenset[str], str]:
    """The hosts the sweep may install on, and why there are none when there are none.

    No record, or a record that cannot be read, installs nothing anywhere and says so by name.
    """
    named = f"settings record {REACH_OVERLAY} key install_hosts"
    try:
        chosen = store or resolve_declared_or_lane_store(REACH_OVERLAY, environ)[0]
        record = load_store_setting(
            REACH_OVERLAY, ModelHostUnitsReachOverlay, environ, store=chosen
        )
    except NodeOverlayNotFoundError:
        return frozenset(), f"no reach record: {named}"
    except (NodeOverlayError, OSError, ValueError) as exc:
        return frozenset(), f"reach record unread: {named} ({type(exc).__name__})"
    return frozenset(record.install_hosts), ""


def declared_inputs(
    row: Mapping[str, Any] | None, host_name: str, root: Path
) -> dict[str, str]:
    """The inputs the lab host table declares for ``host_name``, by request field name.

    ``row`` is the host's row of the sweeper's snapshot; None declares only the host name. An
    ``overlays_root`` key means the row declares that clone.
    """
    if not host_name:
        return {}
    found = {"host_name": host_name, "ledger_host_name": host_name}
    if row is None:
        return found
    if row.get("ledger_path"):
        found["ledger_path"] = str(row["ledger_path"]).replace(
            "$OMNI_HOME", str(root), 1
        )
    if any(clone.get("repo") == OVERLAYS_REPO for clone in row.get("clones") or ()):
        try:
            declared = declared_overlay_root({"hosts": [dict(row)]}, host_name, root)
            found["overlays_root"] = os.path.normpath(str(declared))
        except OverlayRootRefusedError:
            # Declared but unusable is not absent: the installer refuses it by name.
            found["overlays_root"] = ""
    return found


def merge_declared_inputs(
    from_unit_file: Mapping[str, str], declared: Mapping[str, str]
) -> tuple[dict[str, str], tuple[str, ...]]:
    """``declared`` (the lab host table) leads and the installed unit file fills only what it lacks.

    The second value names each input both hold with different values; it carries no value (OMN-28581).
    """
    merged = dict(from_unit_file)
    merged.update({name: value for name, value in declared.items() if value})
    differing = sorted(
        name
        for name in from_unit_file.keys() & declared.keys()
        if from_unit_file[name]
        and declared[name]
        and from_unit_file[name] != declared[name]
    )
    return merged, tuple(differing)


def declared_rerender(
    root: Path,
    unit: str,
    home: Path,
    units: Mapping[str, Mapping[str, Any]],
    declared: Mapping[str, str],
) -> tuple[ModelRegistryUnitsRequest, tuple[str, ...]]:
    """The re-render request and the names of the inputs on which ``declared`` and the unit file differ.

    A path override read back from the old file never hides what the table declares.
    """
    old = trees.rerender_request(root, unit, str(home))
    spec = units.get(unit) or {}
    donor = units.get(str(spec.get("environment_from"))) or {}
    templates = {**donor.get("environment", {}), **(spec.get("environment") or {})}
    fields = set(ModelRegistryUnitsRequest.model_fields)
    named = {name: value for name, value in declared.items() if name in fields}
    merged, differing = merge_declared_inputs(
        {name: str(getattr(old, name)) for name in named}, named
    )
    kept = dict(old.path_overrides)
    for name, value in old.path_overrides.items():
        template = str(templates.get(name, ""))
        if "{overlays_root}" in template and "overlays_root" in declared:
            root_now = declared["overlays_root"]
            if root_now and root_now not in value.split(os.pathsep):
                differing = tuple(dict.fromkeys((*differing, "overlays_root")))
            del kept[name]
        elif "{host_name}" in template and declared.get("host_name"):
            del kept[name]
    request = ModelRegistryUnitsRequest.model_validate(
        {**old.model_dump(), **merged, "path_overrides": kept}
    )
    return request, differing


def _missing_inputs(
    spec: Mapping[str, Any], request: ModelRegistryUnitsRequest
) -> list[str]:
    """The required inputs of a unit that no source gives a value for."""
    missing = []
    for name in spec.get("required_environment_inputs") or []:
        if name in (spec.get("environment") or {}):
            continue
        field = (spec.get("environment_inputs") or {}).get(name)
        if field and getattr(request, field, ""):
            continue
        missing.append(str(field or name))
    return missing


def _unfilled_input(reason: str) -> str:
    """The input an installer refusal says it lacks; empty when the reason is another."""
    if "does not set" not in reason and "needs" not in reason:
        return ""
    found = _UNFILLED.search(reason)
    return found.group(1) if found else ""


def read_units(
    root: Path,
    home: Path,
    text: str,
    installer: Installer,
    platform_view: Callable[[dict[str, Any]], dict[str, Any]],
    platform: str,
    *,
    declared_values: Mapping[str, str] | None = None,
    table_unread: bool = False,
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
            why = _held_back(root, unit, spec, policy, absent=True)
            rows.append(
                ModelHostUnitRow(
                    unit=unit, state="not_installed", detail=why, installable=not why
                )
            )
            continue
        if table_unread:
            rows.append(
                ModelHostUnitRow(unit=unit, state="unread", detail="host_table_unread")
            )
            continue
        try:
            request, differing = declared_rerender(
                root, unit, home, units, declared_values or {}
            )
            lacking = _missing_inputs(spec, request)
            if lacking:
                rows.append(
                    ModelHostUnitRow(
                        unit=unit,
                        state="unread",
                        detail=f"input_missing: {','.join(lacking)}",
                    )
                )
                continue
            done = installer(
                ModelRegistryUnitsRequest.model_validate(
                    {**request.model_dump(), "mode": "status"}
                )
            )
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
                    unit=unit,
                    state="differs",
                    detail=why,
                    installable=not why,
                    input_differences=differing,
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
            name = _unfilled_input(reason)
            rows.append(
                ModelHostUnitRow(
                    unit=unit,
                    state="unread",
                    detail=f"input_missing: {name}" if name else reason[:200],
                )
            )
    return ModelHostUnitsRead(contract_digest=contract_digest(text), rows=tuple(rows))


def install_unit(
    root: Path,
    home: Path,
    unit: str,
    text: str,
    installer: Installer,
    *,
    platform_view: Callable[[dict[str, Any]], dict[str, Any]] = dict,
    host_name: str = "",
    declared_values: Mapping[str, str] | None = None,
    table_unread: bool = False,
    reach_refusal: str = "",
) -> ModelRegistryUnitsResult:
    """Install one stale or missing unit through the declared installer; refused unless the contract lets it restart alone."""
    policy, units = load_policy(text)
    why = "not a unit of the registry units contract"
    spec: dict[str, Any] = {}
    if unit in units:
        spec = platform_view(units[unit])
        absent = not _unit_files(home, str(spec.get("label") or unit))
        why = _held_back(root, unit, spec, policy, absent=absent) or reach_refusal
    if not why and table_unread:
        why = "host_table_unread"
    if not why:
        values = dict(declared_values or declared_inputs(None, host_name, root))
        request, _ = declared_rerender(root, unit, home, units, values)
        lacking = _missing_inputs(spec, request)
        if lacking:
            why = f"input_missing: {','.join(lacking)}"
    if why:
        return ModelRegistryUnitsResult(
            unit=unit,
            mode="install",
            status="failure",
            exit_code=2,
            stderr=f"REFUSED: {unit}: {why}",
        )
    return installer(request)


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
    # Units are rendered with the registry root's resolved path, so a linked folder is resolved first.
    return (
        f'PATH="{policy.remote_path_prefix}:$PATH"; for d in {names}; do '
        'if [ -d "$d/omnimarket" ]; then d=$(cd -P "$d" && pwd -P); cd "$d/omnimarket" && '
        f'exec uv run --frozen --no-sync python -m {_UNITS_MODULE} {words} --omni-home "$d"; fi; done; '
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
        reach: Collection[str] = (),
        reach_note: str = "",
        revision: str = "",
    ) -> None:
        self.reach = frozenset(reach)
        self.reach_note = reach_note
        self.revision = revision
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
                [*self.local_command, *verb, "--omni-home", str(self.root.resolve())],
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
            done = self._call(row, self._verb(row, "read"), self.policy.read_timeout_s)
            lines = done.stdout.strip().splitlines()
            if done.returncode or not lines:
                return f"read exited {done.returncode}: {done.stderr.strip()[-160:]}"
            return ModelHostUnitsRead.model_validate_json(lines[-1])
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            return f"{type(exc).__name__}: {str(exc)[:160]}"

    def host(self, row: ModelHostUnitsTarget, *, repair: bool) -> ModelHostUnitsReport:
        declared = len(self.units)
        reached = row.name in self.reach
        reach = "in_reach" if reached else (self.reach_note or "not_in_reach")
        read = self._read(row)
        if isinstance(read, str):
            return ModelHostUnitsReport(
                host=row.name,
                declared=declared,
                compared=0,
                unread=tuple(self.units),
                unread_reason=read,
                reach=reach,
            )
        rows = {r.unit: r for r in read.rows if r.unit in self.units}
        same = read.contract_digest == contract_digest(self.text)
        differs: list[str] = []
        installed: list[str] = []
        failed: list[str] = []
        only: list[str] = []
        missing: list[str] = []
        unread: list[str] = []
        details: list[str] = []
        differing: list[str] = []
        failures: list[ModelHostUnitFailure] = []
        for unit in self.units:
            seen = rows.get(unit)
            if seen is not None:
                differing += [
                    f"{unit}:{name}(lab_hosts_table!=installed_unit_file)"
                    for name in seen.input_differences
                ]
            if seen is None or seen.state == "unread":
                unread.append(unit)
                if seen is not None and seen.detail.startswith(
                    ("input_missing", "host_table_unread")
                ):
                    details.append(f"{unit}:{seen.detail}")
            elif seen.state == "differs" or (
                seen.state == "not_installed" and self._declared_for(unit, row)
            ):
                (differs if seen.state == "differs" else missing).append(unit)
                # Both sides must allow it: the host's row and this contract's set.
                if (
                    not (same and seen.installable and reached)
                    or unit in self.policy.protected
                ):
                    only.append(unit)
                elif repair:
                    ok, revision = self._install(row, self._verb(row, "install", unit))
                    if ok:
                        installed.append(unit)
                    else:
                        failed.append(unit)
                        failures.append(
                            ModelHostUnitFailure(unit=unit, revision=revision)
                        )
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
            missing=tuple(missing),
            unread=tuple(unread),
            unread_reason=""
            if same
            else "the host's registry units contract is not this one",
            reach=reach,
            unread_details=tuple(details),
            input_differences=tuple(differing),
            failures=tuple(failures),
        )

    def _declared_for(self, unit: str, row: ModelHostUnitsTarget) -> bool:
        """Whether the unit's ``hosts`` list names this host: ``every`` or its row name."""
        declared = set(self.units[unit].get("hosts") or ())
        return bool(declared & {"every", row.name})

    def _verb(self, row: ModelHostUnitsTarget, *words: str) -> list[str]:
        """``words`` for ``row``'s host, with its name and its row of the one host table snapshot."""
        snapshot = ["--host-row", row.declared_row] if row.declared_row else []
        return [*words, "--host-name", row.name, *snapshot]

    def _install(
        self, row: ModelHostUnitsTarget, verb: Sequence[str]
    ) -> tuple[bool, str]:
        """Whether the install ended well, and the revision it was installing."""
        try:
            done = self._call(row, verb, self.policy.install_timeout_s)
        except (OSError, subprocess.TimeoutExpired):
            return False, self.revision
        revision = ""
        with suppress(ValueError, AttributeError, IndexError):
            answer = json.loads(done.stdout.strip().splitlines()[-1])
            revision = str(answer.get("revision") or "")
        return done.returncode == 0, revision or self.revision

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
        f" | missing={names(report.missing)}"
        f" | unread={names(report.unread)} | unread_reason={reason}"
        f" | reach={report.reach.replace('|', '/')}"
        f" | unread_detail={names(report.unread_details)}"
        f" | input_differs={names(report.input_differences)}"
        f" | Host unit comparison for {report.host}: {len(report.differs)} differ,"
        f" {len(report.missing)} missing,"
        f" {len(report.unread)} unread (unread is not equal)."
    )


def send_failure_alarms(
    root: Path,
    report: ModelHostUnitsReport,
    *,
    units: Mapping[str, Mapping[str, Any]],
    report_to: str,
    digest: str,
    at: datetime,
    append: Callable[[str], str],
) -> list[str]:
    """One MSG for each install that failed, not sent again while nothing changed (OMN-28581).

    ``append`` writes a row and returns why it could not. An undelivered alarm is not remembered, so the next
    pass sends it again. Returns the reasons of the undelivered ones.
    """
    path = root / _ALARM_STATE
    sent: dict[str, str] = {}
    with suppress(OSError, ValueError):
        sent = dict(json.loads(path.read_text(encoding="utf-8")))
    failing = {f.unit for f in report.failures}
    for key in [k for k in sent if k.startswith(f"{report.host}/")]:
        unit = key.split("/", 1)[1]
        if unit not in failing and unit not in report.unread:
            del sent[key]
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    host = re.sub(r"[^A-Za-z0-9_.:-]", "-", report.host)
    refused: list[str] = []
    for failure in report.failures:
        key, seen = f"{report.host}/{failure.unit}", f"{failure.revision}|{digest}"
        if sent.get(key) == seen:
            continue
        owner = str(units.get(failure.unit, {}).get("owner") or report_to)
        sender = f"onex-host-reconcile-{host}-{failure.unit}"
        why = append(
            f"{stamp} | MSG | from={sender} | to={report_to}"
            f" | id={stamp}-{sender} | ticket=OMN-28581 | host={report.host}"
            f" | unit={failure.unit} | revision={failure.revision or 'unread'}"
            f" | way_back=onex-host-install-units {failure.unit} --rollback"
            f" | owner={owner} | Install of {failure.unit} on {report.host} failed."
        )
        if why:
            refused.append(why)
        else:
            sent[key] = seen
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sent, sort_keys=True), encoding="utf-8")
    return refused


def unit_sweep_tick(
    root: Path, state_dir: Path, *, check: bool, branch: str, append_command: str
) -> int:
    """One timer tick of the sweep alone: scope ``registry_units``, with a ``last-run.json`` receipt."""
    command = ModelHostReconcileCommand(
        workspace_root=str(root),
        branch=branch,
        mode="check" if check else "repair",
        scope="registry_units",
        ledger_append_command=append_command,
        target_host=socket.gethostname(),
    )
    # The sweep alone evaluates no surface and publishes no event.
    result = _ReconcilePass(
        command,
        cast("ProtocolHostReconcileEvaluator", None),
        cast("ProtocolHostReconcileEventPublisher", None),
        "",
    ).run_unit_sweep()
    for diagnostic in result.diagnostics:
        sys.stderr.write(f"[host-units-sweep] {diagnostic}\n")
    code = 0 if result.exit_code == 4 else result.exit_code
    state_dir.mkdir(parents=True, exist_ok=True)
    held = state_dir / "last-run.json.tmp"
    held.write_text(
        json.dumps(
            {
                "ran_at": datetime.now(UTC).isoformat(),
                "exit_code": code,
                "diagnostics": list(result.diagnostics),
            }
        ),
        encoding="utf-8",
    )
    held.replace(state_dir / "last-run.json")
    return code


def host_verb(
    argv: Sequence[str] | None,
    installer_class: Callable[..., Any],
    platform_view: Callable[[dict[str, Any]], dict[str, Any]],
    platform: str,
) -> int:
    """One host's side of the sweep: ``read`` every unit, or ``install`` one; prints one JSON line."""
    parser = argparse.ArgumentParser(prog="node_host_reconcile_effect.units")
    # With no verb this is the sweeping host's timer tick (``unit_sweep_tick``).
    parser.add_argument(
        "verb", nargs="?", choices=("read", "install", "tick"), default="tick"
    )
    parser.add_argument("unit", nargs="?", default="")
    parser.add_argument("--omni-home", dest="workspace_root", required=True)
    parser.add_argument("--host-name", default="")
    parser.add_argument("--host-row", default="")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--branch", default="dev")
    parser.add_argument("--ledger-append-command", default="")
    parser.add_argument("--check", action="store_true", help="report, install nothing")
    parser.add_argument("--probe", action="store_true", help="parse and exit")
    args = parser.parse_args(argv)
    if args.probe:
        return 0
    root, home = Path(args.workspace_root), Path("~").expanduser()
    if args.verb == "tick":
        if args.state_dir is None:
            parser.error("the tick needs --state-dir")
        return unit_sweep_tick(
            root,
            args.state_dir,
            check=args.check,
            branch=args.branch,
            append_command=args.ledger_append_command,
        )
    text = contract_text()
    host_row: dict[str, Any] | None = None
    unread = False
    if args.host_row:
        try:
            host_row = dict(json.loads(args.host_row))
        except (ValueError, TypeError):
            unread = True
    values = declared_inputs(host_row, args.host_name, root)
    # A given row is the installer's whole host table: the sweeper's one snapshot (OMN-28581).
    table = None if host_row is None else ModelHostUnitsRowTable(hosts=(host_row,))
    installer: Installer = installer_class(
        **({} if table is None else {"hosts": lambda: table})
    ).handle
    if args.verb == "read":
        read = read_units(
            root,
            home,
            text,
            installer,
            platform_view,
            platform,
            declared_values=values,
            table_unread=unread,
        )
        sys.stdout.write(read.model_dump_json() + "\n")
        return 0
    reach, note = read_reach()
    done = install_unit(
        root,
        home,
        args.unit,
        text,
        installer,
        platform_view=platform_view,
        host_name=args.host_name,
        declared_values=values,
        table_unread=unread,
        reach_refusal=""
        if args.host_name in reach
        else note or f"{args.host_name or 'this host'} is not in the install reach",
    )
    sys.stdout.write(done.model_dump_json() + "\n")
    return done.exit_code


def run_bounded(argv: Sequence[str], limit: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=limit, check=False
    )


def _cut(marker: Path) -> str:
    """When the history was cut and at which commits, as the report line says it."""
    at = datetime.fromtimestamp(marker.stat().st_mtime, UTC)
    return f"cut_at={at:%Y-%m-%dT%H:%M:%SZ} boundary={','.join(marker.read_text().split())}"


def _parse_guard_readback(stdout: str) -> tuple[str, str, int, tuple[str, ...]]:
    live_dir, source_dir, checked = "", "", 0
    drifted = []
    for line in stdout.splitlines():
        line = line.strip()
        if line.startswith("live hooks dir: "):
            live_dir = line.removeprefix("live hooks dir: ")
        elif line.startswith("tracked source: "):
            source_dir = line.removeprefix("tracked source: ")
        else:
            cells = line.split(maxsplit=1)
            if not cells or cells[0] not in {
                "ok",
                "MISSING",
                "DRIFTED",
                "UNSET",
                "OTHER",
                "SKIP",
            }:
                continue
            if cells[0] == "SKIP":
                continue
            checked += 1
            if cells[0] != "ok":
                drifted.append(line)
    return live_dir, source_dir, checked, tuple(drifted)


class HandlerHostReconcileEffect:
    """Host-local effects; every request owns independent run state."""

    def __init__(
        self,
        *,
        evaluator: ProtocolHostReconcileEvaluator,
        publisher: ProtocolHostReconcileEventPublisher,
        completed_topic: str,
        slack_topic: str,
    ) -> None:
        self.evaluator = evaluator
        self.publisher = publisher
        self.completed_topic = completed_topic
        self.slack_topic = slack_topic

    def handle(self, command: ModelHostReconcileCommand) -> ModelHostReconcileRunResult:
        previous: dict[int, Callable[[int, FrameType | None], object] | int | None] = {}

        def interrupt(signum: int, frame: FrameType | None) -> None:
            raise ReconcileStopError(
                3, f"INDETERMINATE: interrupted by signal {signum}"
            )

        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous[signum] = signal.signal(signum, interrupt)
        try:
            reconcile = _ReconcilePass(
                command, self.evaluator, self.publisher, self.slack_topic
            )
            alone = {
                "pinned_trees": reconcile.run_pinned_trees,
                "registry_units": reconcile.run_unit_sweep,
            }
            result = alone.get(command.scope, reconcile.run)()
        finally:
            for restored_signum, handler in previous.items():
                signal.signal(restored_signum, handler)
        # A single pass is not a host reconcile run: it publishes no run-completed event.
        if command.scope in alone:
            return result
        if result.exit_code:
            result = self._raise_failure(command, reconcile, result)
        try:
            self.publisher.publish(self.completed_topic, result)
        except Exception as exc:
            result = result.model_copy(
                update={
                    "diagnostics": (
                        *result.diagnostics,
                        f"WARNING: could not publish run-completed event: {exc}",
                    )
                }
            )
        return result

    def _raise_failure(
        self,
        command: ModelHostReconcileCommand,
        reconcile: _ReconcilePass,
        result: ModelHostReconcileRunResult,
    ) -> ModelHostReconcileRunResult:
        """One FRICTION row and one alert for a non-zero exit, on the first failure (OMN-26216).

        The exit-2 path of ``finish`` has already alerted (``reconcile.alerted``); every other non-zero exit
        reaches here with nothing sent. Neither write changes the exit code: a writer that fails is a
        diagnostic on the result.
        """
        detail = next(
            (
                line
                for line in reversed(result.diagnostics)
                if line.startswith(("INDETERMINATE", "TIMEOUT", "REFUSED", "LOCK"))
            ),
            result.diagnostics[-1] if result.diagnostics else "no diagnostic",
        )
        receipt = reconcile.receipt_path()
        notes: list[str] = []
        failed = append_friction(
            append_command=command.ledger_append_command,
            host=result.host,
            row=failure_friction_row(
                at=datetime.now(UTC),
                host=result.host,
                exit_code=result.exit_code,
                detail=detail,
                receipt=receipt,
            ),
        )
        if failed:
            notes.append(f"WARNING: could not write the failure FRICTION row: {failed}")
        if not reconcile.alerted:
            text = failure_alert_text(
                host=result.host,
                exit_code=result.exit_code,
                detail=detail,
                receipt=receipt,
                root=str(reconcile.root),
            )
            try:
                if command.alert_command:
                    subprocess.run(
                        [*shlex.split(command.alert_command), text],
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                elif reconcile.env.get("SLACK_CHANNEL_ID"):
                    self.publisher.publish(
                        self.slack_topic,
                        ModelHostReconcileSlackCommand(
                            channel=reconcile.env["SLACK_CHANNEL_ID"],
                            text=f"*OmniNode workspace reconcile FAILED* ({result.host})\n{text}",
                            idempotency_key=(
                                f"host-reconcile|{result.host}|{command.correlation_id}"
                            ),
                            correlation_id=command.correlation_id,
                        ),
                    )
            except Exception as exc:
                notes.append(f"WARNING: could not deliver the failure alert: {exc}")
        if not notes:
            return result
        return result.model_copy(update={"diagnostics": (*result.diagnostics, *notes)})


class _ReconcilePass:
    def __init__(
        self,
        request: ModelHostReconcileCommand,
        evaluator: ProtocolHostReconcileEvaluator,
        publisher: ProtocolHostReconcileEventPublisher,
        slack_topic: str,
    ) -> None:
        self.request = request
        self.publisher = publisher
        self.slack_topic = slack_topic
        contract = yaml.safe_load(
            (Path(__file__).parent.parent / "contract.yaml").read_text()
        )
        self.receipt_schema = str(contract["metadata"]["receipt_schema"])
        self.mirror_root = Path(contract["lab_mirrors"]["directory"]).expanduser()
        self.mirror_lock_suffix = contract["lab_mirrors"]["ensure_lock_suffix"]
        self.evaluator = evaluator
        self.facts: list[ModelSurfaceFact] = []
        self.deadline = time.monotonic() + request.run_timeout_s
        self.root = Path(request.workspace_root)
        self.scripts = self.root / "omnibase_infra" / "scripts"
        self.verifier = self.scripts / "reconcile_verify_movement.py"
        self.host = socket.gethostname()
        self.owner_prefix: list[str] = []
        self._clone_lock_policy: ModelCloneLockPolicy | None = None
        self.surfaces: list[ModelSurfaceDecision] = []
        self.diagnostics: list[str] = []
        self.floor_stamped = False
        self.pinned: list[ModelPinnedTreeRow] = []
        # Installed units that lack a required input (OMN-27963).
        self.missing_inputs: list[str] = []
        # What the unit sweep met: installs that failed, and whether it or a message of it did not get through.
        self.install_failures = 0
        self.sweep_fault = False
        # Set when `finish` has sent the surface-failure alert, so a failure row never alerts twice.
        self.alerted = False
        self.child: subprocess.Popen[str] | None = None
        self.lock = self.root / ".onex-reconcile-host.lock"
        self.acquired = False
        self.holder_record = ""
        self.env = scrub_git_location_env()
        self.env["GIT_OPTIONAL_LOCKS"] = "0"

    def say(self, text: str) -> None:
        self.diagnostics.append(text)

    def command(
        self,
        args: list[str],
        *,
        owner: bool = False,
        input_text: str | None = None,
        discard_stdout: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        label = " ".join([Path(args[0]).name, *args[1:3]])
        if Path(args[0]).name == "git":
            skip = False
            for arg in args[1:]:
                if skip:
                    skip = False
                elif arg in ("-C", "-c"):
                    skip = True
                elif not arg.startswith("-"):
                    label = f"git {arg}"
                    break
        return self._spawn(
            label,
            args,
            owner=owner,
            input_text=input_text,
            discard_stdout=discard_stdout,
        )

    def _store_holder(self, text: str) -> None:
        # Replace the record atomically: a reader (a reclaimer, or a child that
        # copies it) must never catch the file truncated and half written.
        staging = self.lock / "holder.tmp"
        staging.write_text(text)
        os.replace(staging, self.lock / "holder")

    def _write_holder(self) -> None:
        if self.acquired:
            text = self.holder_record
            if self.child is not None:
                text += (
                    f"child_pgid={self.child.pid}\n"
                    f"child_started_at={datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}\n"
                )
            # The child line is for a reclaimer; failing to record it must not
            # replace the run's own outcome.
            with suppress(OSError):
                self._store_holder(text)

    def _spawn(
        self,
        label: str,
        args: list[str],
        *,
        owner: bool = False,
        input_text: str | None = None,
        discard_stdout: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ReconcileStopError(
                5,
                f"TIMEOUT: the reconcile run exceeded its {self.request.run_timeout_s}s bound "
                f"before {label}",
            )
        run_bound = remaining < self.request.step_timeout_s
        command = (self.owner_prefix if owner else []) + args
        self.child = subprocess.Popen(
            command,
            stdin=subprocess.PIPE if input_text is not None else None,
            stdout=subprocess.DEVNULL if discard_stdout else subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
            env=self.env,
        )
        try:
            self._write_holder()
            stdout, stderr = self.child.communicate(
                input=input_text, timeout=min(self.request.step_timeout_s, remaining)
            )
            return subprocess.CompletedProcess(
                command, self.child.returncode, stdout, stderr
            )
        except subprocess.TimeoutExpired as exc:
            self.stop_child()
            bound = (
                f"the reconcile run's {self.request.run_timeout_s}s bound"
                if run_bound
                else f"{self.request.step_timeout_s}s"
            )
            raise ReconcileStopError(
                5, f"TIMEOUT: {label} exceeded {bound}; killed its process group"
            ) from exc
        except BaseException:
            self.stop_child()
            raise
        finally:
            self.child = None
            self._write_holder()

    def verify(
        self, *args: str, owner: bool = False
    ) -> subprocess.CompletedProcess[str]:
        return self.command([sys.executable, str(self.verifier), *args], owner=owner)

    def git(self, clone: Path, *args: str, owner: bool = False) -> str:
        result = self.command(["git", "-C", str(clone), *args], owner=owner)
        return result.stdout.strip() if result.returncode == 0 else ""

    def setup(self) -> tuple[list[str], list[str]]:
        if self.request.target_host and self.request.target_host != self.host:
            raise ReconcileStopError(
                3,
                (
                    f"INDETERMINATE: command targets {self.request.target_host}, not {self.host}"
                ),
            )
        if not self.root.is_dir():
            raise ReconcileStopError(
                3, f"INDETERMINATE: OMNI_HOME does not exist: {self.root}"
            )
        if shutil.which("git") is None:
            raise ReconcileStopError(3, "INDETERMINATE: git is not on PATH.")
        for path, label in (
            (self.verifier, "verifier"),
            (
                self.scripts / "runtime_build/sibling_clone_manifest.sh",
                "clone manifest",
            ),
            (self.scripts / "reconcile_privilege_lib.sh", "privilege library"),
        ):
            if not path.is_file():
                raise ReconcileStopError(3, f"INDETERMINATE: {label} missing at {path}")
        # Read the shared manifest; never maintain a second sibling census.
        probe = self.command(
            [
                "bash",
                "-c",
                'source "$1"; printf "%s\\n" "${SIBLING_CLONE_MANIFEST[@]}"; '
                'printf "%s\\n" "---DISTS---"; '
                'printf "%s\\n" "${SIBLING_CLONE_MANIFEST_DIST_NAMES[@]}"',
                "manifest",
                str(self.scripts / "runtime_build/sibling_clone_manifest.sh"),
            ]
        )
        # printf's format beginning with '-' needs an explicit format string.
        lines = probe.stdout.splitlines()
        if "---DISTS---" not in lines:
            raise ReconcileStopError(3, "INDETERMINATE: cannot read clone manifest")
        split = lines.index("---DISTS---")
        return lines[:split], [n for n in lines[split + 1 :] if n != "omnimarket"]

    def report_holder(self) -> None:
        """A check never takes the lock. A live holder is a repair in flight, so it stops (4)."""
        if not self.lock.is_dir():
            return
        fields = read_holder(self.lock)
        pid, host = fields.get("pid", ""), fields.get("host", "")
        started = fields.get("started_at") or "<unrecorded>"
        try:
            holder_path = self.lock / "holder"
            age: float | None = (
                time.time()
                - (holder_path if holder_path.is_file() else self.lock).stat().st_mtime
            )
        except OSError:
            age = None
        if not pid or not host or host != self.host:
            reclaimable = age is not None and age > self.request.lock_stale_s
        else:
            reclaimable = age is not None and not _live(pid)
        if reclaimable:
            self.say(
                f"lock {self.lock} is stale (pid {pid or '<unrecorded>'} on "
                f"{host or '<unrecorded>'} since {started}); this check does not take it"
            )
            return
        raise ReconcileStopError(
            4,
            f"another reconcile-host is running ({self.lock}); nothing to do. this run "
            f"reconciled NOTHING; held by pid {pid or '<unrecorded>'} on "
            f"{host or '<unrecorded>'} since {started}; this check does not take it",
        )

    def acquire(self) -> None:
        try:
            self._take_lock()
        except OSError as exc:
            # A check run mutates nothing, so a registry root it cannot write
            # (a lane sandbox mounts it read-only) is not a reason to withhold
            # the host's verdict. Repair mode never reaches this arm: it
            # mutates the host and must hold the lock, so it still stops.
            if (
                self.request.mode != "check"
                or self.acquired
                or exc.errno not in _UNWRITABLE_ROOT_ERRNOS
            ):
                raise
            self.say(
                f"check mode: the host lock {self.lock} cannot be written "
                f"({exc.strerror}); the check ran without it."
            )

    def _take_lock(self) -> None:
        try:
            self.lock.mkdir()
        except FileExistsError:
            holder_path = self.lock / "holder"
            fields = read_holder(self.lock)
            try:
                age = (
                    time.time()
                    - (holder_path if holder_path.is_file() else self.lock)
                    .stat()
                    .st_mtime
                )
            except OSError:
                age = None
            pid, host = fields.get("pid", ""), fields.get("host", "")
            reclaim = ""
            if age is not None:
                if not pid or not host:
                    if age > self.request.lock_stale_s:
                        reclaim = (
                            f"no readable holder record and the lock is {int(age)}s old"
                        )
                elif host != self.host:
                    if age > self.request.lock_stale_s:
                        reclaim = (
                            f"holder pid {pid} is on host {host}, not this one, "
                            f"and the lock is {int(age)}s old"
                        )
                elif not _live(pid):
                    reclaim = (
                        f"holder pid {pid} on this host is not running, "
                        f"and the lock is {int(age)}s old"
                    )
            if not reclaim:
                if pid.isdigit() and int(pid) > 0 and host == self.host and _live(pid):
                    try:
                        started = datetime.strptime(
                            fields.get("started_at", ""), "%Y-%m-%dT%H:%M:%SZ"
                        ).replace(tzinfo=UTC)
                        live_age = int(time.time() - started.timestamp())
                    except ValueError:
                        live_age = 0
                    if live_age > self.request.max_holder_age_s:
                        confirmed, evidence = confirm_reconcile_holder(
                            fields, self.host
                        )
                        if confirmed:
                            termination = terminate_holder(fields)
                            # A terminated holder releases the lock itself; a
                            # peer may take it before this run does.
                            if self.lock.exists() and read_holder(self.lock).get(
                                "pid"
                            ) not in (
                                None,
                                pid,
                            ):
                                raise ReconcileStopError(
                                    4,
                                    f"{termination}; another reconcile-host took the lock "
                                    f"after it; nothing to do.",
                                ) from None
                            reclaim = (
                                f"holder pid {pid} on {host} held it for {live_age}s "
                                f"(max {self.request.max_holder_age_s}s); {evidence}; {termination}"
                            )
                        else:
                            self.say(
                                f"Remedy: inspect pid {pid} on {host} and stop it "
                                f"only after confirming why it is stuck; the next "
                                f"tick will reclaim the dead holder."
                            )
                            self.say(f"not terminated: {evidence}")
                            raise ReconcileStopError(
                                6,
                                (
                                    f"STALE-LIVE-HOLDER: pid {pid} on {host} has held "
                                    f"the lock for {live_age}s "
                                    f"(max {self.request.max_holder_age_s}s); "
                                    f"this run does not kill it"
                                ),
                            ) from None
                if not reclaim:
                    raise ReconcileStopError(
                        4,
                        (
                            f"another reconcile-host is running ({self.lock}); "
                            f"nothing to do. this run reconciled NOTHING; held "
                            f"by pid {pid or '<unrecorded>'} on {host or '<unrecorded>'} "
                            f"since {fields.get('started_at', '<unrecorded>')}"
                        ),
                    ) from None
            self.say(f"RECLAIMING a stale reconcile-host lock: {reclaim}")
            with suppress(FileNotFoundError):
                shutil.rmtree(self.lock)
            try:
                self.lock.mkdir()
            except FileExistsError as exc:
                raise ReconcileStopError(
                    4,
                    "another reconcile-host took the lock during the reclaim; nothing to do.",
                ) from exc
        self.acquired = True
        self.holder_record = (
            f"pid={os.getpid()}\nhost={self.host}\nstarted_at={datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}\n"
            "holder=host-reconcile\n"
        )
        self._store_holder(self.holder_record)

    def plan_owner(self, repos: list[str]) -> None:
        # Reuse the existing privilege library, including root/runuser behavior.
        probe = self.command(
            [
                "bash",
                "-c",
                'source "$1"; rp_plan_privileges "$2"; rc=$?; '
                'printf "%s\\n" "$RP_OWNER" "$CURRENT_USER"; '
                'printf "%s\\n" "${RUN_AS[@]}"; exit "$rc"',
                "privileges",
                str(self.scripts / "reconcile_privilege_lib.sh"),
                str(self.root),
            ]
        )
        lines = probe.stdout.splitlines()
        owner = lines[0] if lines else "<unknown>"
        current = lines[1] if len(lines) > 1 else "<unknown>"
        if probe.returncode:
            raise ReconcileStopError(
                3,
                (
                    f"INDETERMINATE: {self.root} is owned by {owner}, "
                    f"but this process runs as {current} and cannot become that user "
                    f"(privilege plan exit {probe.returncode}); run "
                    f"as its owner, or root with runuser."
                ),
            )
        self.owner_prefix = [part for part in lines[2:] if part]
        if self.owner_prefix:
            self.say(
                f"writing as {owner} (owner of {self.root}); this process is {current}"
            )
        for repo in repos:
            probe = self.command(
                [
                    "bash",
                    "-c",
                    'source "$1"; rp_surface_owner "$2"',
                    "owner",
                    str(self.scripts / "reconcile_privilege_lib.sh"),
                    str(self.root / repo),
                ]
            )
            actual = probe.stdout.strip()
            if actual and actual != owner:
                raise ReconcileStopError(
                    3,
                    (
                        f"INDETERMINATE: the clones under {self.root} do "
                        f"not share one owner; {repo} is owned by {actual}, "
                        f"registry by {owner}."
                    ),
                )

    def step(self, label: str, args: list[str], *, owner: bool = False) -> None:
        result = self._spawn(label, args, owner=owner)
        for line in (result.stdout + result.stderr).splitlines():
            self.say(line)
        if result.returncode:
            self.say(f"{label} exited non-zero; the readback below is what decides.")

    def stop_child(self) -> None:
        if self.child is None:
            return
        try:
            _signal_holder(self.child.pid, signal.SIGTERM, group=True)
            self.child.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            _signal_holder(self.child.pid, signal.SIGKILL, group=True)
            with suppress(subprocess.TimeoutExpired):
                self.child.communicate(timeout=5)

    def receipt_path(self) -> str:
        if self.request.receipt:
            return self.request.receipt
        # A check writes a receipt only when one is requested.
        if self.request.mode == "check":
            return ""
        return str(self.root / ".onex-workspace-reconcile.json")

    def evaluate(
        self, facts: tuple[ModelSurfaceFact, ...]
    ) -> ModelHostReconcileDecisions:
        return self.evaluator.handle(
            ModelHostReconcileEvaluateRequest(
                mode=self.request.mode,
                workspace_root=str(self.root),
                scripts_dir=str(self.scripts),
                rerun_command=f"python -m omnimarket.nodes.node_host_reconcile_effect --omni-home {self.root}",
                # The evaluator always prints a receipt line, so say when there is none.
                receipt_path=self.receipt_path() or "none requested",
                facts=facts,
            )
        )

    def movement(self, surface: str, before: str, after: str, target: str) -> None:
        self.facts.append(
            ModelSurfaceMovementFact(
                surface=surface, before=before, after=after, target=target
            )
        )

    def retire_repositories(self) -> set[str]:
        """Back up and remove retired clones before any sync delegate can run."""
        policy = load_retirement_policy()
        retired = set(policy.retired_repositories)
        roots = [
            self.root,
            *sorted(
                path
                for path in self.root.iterdir()
                if path.name not in retired
                and not path.is_symlink()
                and (path / ".git").exists()
            ),
        ]
        for name in sorted(retired):
            clone = self.root / name
            if not clone.exists() and not clone.is_symlink():
                continue
            surface = f"retired-clone:{name}"
            if self.request.mode == "check":
                self.movement(surface, "present", "present", "absent")
                continue
            try:
                self._retire_clone(clone, policy.backup_directory)
            except (OSError, ValueError) as exc:
                self.facts.append(
                    ModelSurfaceUnhealthyFact(surface=surface, reason=str(exc))
                )
                continue
            self.movement(surface, "present", "absent", "absent")
        refused = False
        for root in roots:
            for finding in retired_repository_findings(root, policy):
                refused = True
                self.facts.append(
                    ModelSurfaceUnhealthyFact(
                        surface="retired-repository-targets",
                        reason=(
                            f"{root / finding.path}: {finding.repository} "
                            f"({finding.kind}); remove the retired target before syncing"
                        ),
                    )
                )
        if refused:
            raise ReconcileStopError(2, "REFUSED: retired repository in sync inputs")
        return retired

    def _retire_clone(self, clone: Path, backup_directory: str) -> None:
        # A bundle cannot preserve uncommitted files or another worktree's
        # state. Refuse these cases rather than erase work a bundle cannot hold.
        if clone.is_symlink() or not (clone / ".git").is_dir():
            raise ValueError(f"{clone}: retired path is not a standalone clone")
        if (clone / ".git").is_symlink():
            raise ValueError(f"{clone}: symbolic git directory is refused")

        def git(*args: str) -> str:
            result = self.command(["git", "-C", str(clone), *args], owner=True)
            if result.returncode:
                raise ValueError(
                    f"{clone}: git {args[0]} failed: {result.stderr.strip()}"
                )
            return result.stdout.strip()

        if Path(git("rev-parse", "--show-toplevel")).resolve() != clone.resolve():
            raise ValueError(f"{clone}: repository root differs from retired path")
        if len(git("worktree", "list", "--porcelain").split("worktree ")) != 2:
            raise ValueError(f"{clone}: linked worktrees must be archived separately")
        if git("rev-parse", "--is-shallow-repository") != "false":
            raise ValueError(
                f"{clone}: shallow history cannot be preserved in a full bundle"
            )
        status = git("status", "--porcelain", "--untracked-files=all", "--ignored")
        if status:
            raise ValueError(
                f"{clone}: dirty or ignored files are outside bundle coverage"
            )
        head = git("rev-parse", "HEAD")
        refs = git("show-ref", "--head")
        archive = self.root / backup_directory
        if not archive.resolve().is_relative_to(self.root.resolve()):
            raise ValueError("retirement backup escapes the workspace")
        if any(
            archive.resolve().is_relative_to((self.root / name).resolve())
            for name in load_retirement_policy().retired_repositories
        ):
            raise ValueError("retirement backup is inside a retired clone")
        made = self.command(["mkdir", "-p", "--", str(archive)], owner=True)
        if made.returncode:
            raise ValueError(
                f"cannot create retirement backup directory: {made.stderr}"
            )
        bundle = archive / f"{clone.name}-{self.request.correlation_id}.bundle"
        staging = bundle.with_suffix(".bundle.partial")
        if bundle.exists() or staging.exists():
            raise ValueError(
                f"{clone}: retirement backup already exists; refusing overwrite"
            )
        git("bundle", "create", str(staging), "--all", "HEAD")
        git("bundle", "verify", str(staging))
        if f"{head} HEAD" not in git("bundle", "list-heads", str(staging)).splitlines():
            raise ValueError(f"{clone}: bundle does not contain the checkout HEAD")
        if not staging.is_file() or staging.stat().st_size == 0:
            raise ValueError(f"{clone}: retirement backup is missing or empty")
        # Persist the verified bundle and its directory entry before deleting
        # the only checkout. A failed verification leaves the clone intact.
        with staging.open("rb") as stream:
            os.fsync(stream.fileno())
        os.replace(staging, bundle)
        directory_fd = os.open(archive, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        if (
            git("rev-parse", "HEAD") != head
            or git("show-ref", "--head") != refs
            or len(git("worktree", "list", "--porcelain").split("worktree ")) != 2
            or git("status", "--porcelain", "--untracked-files=all", "--ignored")
        ):
            raise ValueError(f"{clone}: clone changed during backup; retained {bundle}")
        self.say(
            f"retirement backup verified: {clone.name} head={head} bundle={bundle}"
        )
        shutil.rmtree(clone)
        if clone.exists():
            raise ValueError(f"{clone}: retired clone is still present after removal")
        self.say(f"retired clone removed: {clone.name}")

    def clone_lock_policy(self) -> ModelCloneLockPolicy:
        """The declared persistent flock names, loaded once on first lock line."""
        if self._clone_lock_policy is None:
            self._clone_lock_policy = load_clone_lock_policy()
        return self._clone_lock_policy

    def reconcile_lab_mirrors(self) -> None:
        """Check each bare cache under the same sibling flock as lab-run ensure."""
        for mirror in sorted(self.mirror_root.glob("*.git")):
            if mirror.is_symlink() or not (mirror / "HEAD").is_file():
                continue
            surface = f"mirror:{mirror.stem}"
            lock = mirror.with_suffix(self.mirror_lock_suffix)
            try:
                # A check never creates a lock or proceeds without one. Never
                # follow a lock link or truncate a concurrent writer's file.
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                if self.request.mode == "repair":
                    flags |= os.O_CREAT
                with os.fdopen(os.open(lock, flags, 0o666)) as handle:
                    wait_for_flock(
                        handle,
                        lock,
                        min(
                            self.request.step_timeout_s,
                            self.deadline - time.monotonic(),
                        ),
                    )
                    self._check_lab_mirror(mirror, surface)
            except ReconcileStopError as exc:
                self.facts.append(
                    ModelSurfaceIndeterminateFact(surface=surface, detail=exc.detail)
                )
                raise
            except OSError as exc:
                self.facts.append(
                    ModelSurfaceIndeterminateFact(
                        surface=surface,
                        detail=f"cannot check under {lock.name}: {exc.strerror or type(exc).__name__}",
                    )
                )

    def _check_lab_mirror(self, mirror: Path, surface: str) -> None:
        """Read back connectivity even after a successful fetch. Local refs can be unique."""
        bare = self.git(
            mirror, "--git-dir=.", "rev-parse", "--is-bare-repository", owner=True
        )
        if bare == "false":
            return
        if bare != "true":
            self.facts.append(
                ModelSurfaceIndeterminateFact(
                    surface=surface, detail="git could not identify the bare repository"
                )
            )
            return
        fsck = [
            "git",
            "-C",
            str(mirror),
            "fsck",
            "--connectivity-only",
            "--no-dangling",
            "--no-progress",
        ]
        if not self.command(fsck, owner=True, discard_stdout=True).returncode:
            self.movement(surface, "connected", "connected", "connected")
            return

        reason = "git fsck failed in check mode"
        if self.request.mode == "repair":
            # Source-only refspecs: fetch every branch and tag without applying
            # the mirror's ref map or pruning locally pushed refs. Stream the
            # list on stdin so a large advertisement cannot exceed ARG_MAX.
            refs = self.git(
                mirror, "ls-remote", "--refs", "--heads", "--tags", "origin", owner=True
            )
            reason = "git fsck failed and no origin branches or tags were readable"
            if refs:
                fetch = self._fetch_objects(
                    mirror,
                    "--refetch",
                    "--stdin",
                    "origin",
                    input_text="".join(
                        line.partition("\t")[2] + "\n" for line in refs.splitlines()
                    ),
                )
                if not self.command(fsck, owner=True, discard_stdout=True).returncode:
                    self.movement(surface, "disconnected", "connected", "connected")
                    return
                reason = (
                    f"git fsck still failed after refetch exited {fetch.returncode}"
                )
        self.facts.append(ModelSurfaceUnhealthyFact(surface=surface, reason=reason))

    def _fetch_objects(
        self, clone: Path, *args: str, input_text: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        """Fetch named sources without moving refs or running maintenance."""
        return self.command(
            [
                "git",
                "-C",
                str(clone),
                "-c",
                "gc.auto=0",
                "-c",
                "maintenance.auto=false",
                "-c",
                "fetch.writeCommitGraph=false",
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-prune",
                "--no-prune-tags",
                "--no-recurse-submodules",
                "--no-write-fetch-head",
                "--refmap=",
                *args,
            ],
            owner=True,
            input_text=input_text,
        )

    def restore_cut_history(self, listed: list[str]) -> None:
        """Make each listed clone whose history was cut short whole again (OMN-18984).

        A clone cut short answers ``merge-base`` and ``rev-list`` wrongly with no error, and a
        fetch of its branch leaves it cut. A check names it and changes nothing. A folder the
        host's clone list does not name may be cut on purpose: it is named and left alone.
        """
        for clone in sorted(self.root.iterdir()):
            marker = clone / ".git" / "shallow"
            cut = ""
            try:
                if clone.is_symlink() or not marker.is_file():
                    continue
                cut = _cut(marker)
                if clone.name not in listed:
                    self.say(
                        f"history cut short: clone={clone.name} {cut}; "
                        "not in the host's clone list, left alone"
                    )
                elif self.request.mode == "check":
                    self._history_fact(clone, cut, "check mode changes nothing")
                else:
                    self._restore_history(clone, marker, cut)
            except ReconcileStopError as exc:
                self._history_fact(
                    clone, cut, f"not restored: {exc.detail}", refused=True
                )
                raise
            except TimeoutError:
                self._history_fact(
                    clone,
                    cut,
                    "not restored: the clone's sync lock stayed held",
                    refused=True,
                )
            except OSError as exc:
                if clone.name in listed:
                    self._history_fact(clone, cut, f"not restored: {exc}", refused=True)
                else:
                    self.say(f"history not read: clone={clone.name}: {exc}")

    def _restore_history(self, clone: Path, marker: Path, cut: str) -> None:
        """Fetch the missing history under the sync lock, then read it back.

        A plain git process takes no lock of ours, so the verdict is what the clone holds
        after the fetch, never the fetch's exit code alone.
        """
        with self._sync_lock(clone):
            # Another holder of the lock may have repaired it meanwhile.
            if not marker.is_file():
                return
            cut = _cut(marker)
            fetch = self._fetch_objects(clone, "--unshallow", "origin", "HEAD")
            still_cut = marker.exists()
            whole = (
                not still_cut
                and self.command(
                    ["git", "-C", str(clone), "rev-list", "--quiet", "--all"],
                    owner=True,
                ).returncode
                == 0
            )
            if whole:
                how = (
                    "restored to full history"
                    if fetch.returncode == 0
                    else "history is whole, though the repair's fetch exited "
                    f"{fetch.returncode}"
                )
                self.say(f"history cut short: clone={clone.name} {cut}; {how}")
                return
            errors = fetch.stderr.strip().splitlines()
            left = (
                "the history is still cut"
                if still_cut
                else "a commit of the history is missing"
            )
            self._history_fact(
                clone,
                cut,
                f"not restored: fetch exited {fetch.returncode}: "
                f"{errors[0] if errors else left}",
                refused=True,
            )

    def _history_fact(
        self, clone: Path, cut: str, outcome: str, *, refused: bool = False
    ) -> None:
        prefix = "REFUSED " if refused else ""
        line = f"{prefix}history cut short: clone={clone.name} {cut}; {outcome}"
        self.say(line)
        self.facts.append(
            ModelSurfaceUnhealthyFact(surface=f"history:{clone.name}", reason=line)
        )

    @contextmanager
    def _sync_lock(self, clone: Path) -> Iterator[None]:
        """The lock the canonical clone sync takes: its ``refs/`` file, then the older one.

        A check creates neither file and opens neither for writing: it takes the lock on a
        file that exists, which a read-only clone allows.
        """
        handles: list[IO[str]] = []
        try:
            for name in self.clone_lock_policy().persistent_flock_files:
                for path in (
                    clone / ".git" / "refs" / name,
                    clone / ".git" / name,
                ):
                    check = self.request.mode == "check"
                    if not path.exists():
                        if check:
                            continue
                        # As the clone's owner, so the sync can still open it.
                        self.command(["touch", str(path)], owner=True)
                    handles.append(path.open("r" if check else "a"))
                    wait_s = min(
                        self.request.step_timeout_s, self.deadline - time.monotonic()
                    )
                    wait_for_flock(handles[-1], path, wait_s)
            yield
        finally:
            for handle in handles:
                handle.close()

    def _name_unwritable(self, repos: list[str]) -> None:
        """Say which clones a check could not refresh: that is no fault of the clone.

        The probe runs as the clone's owner, the user git writes as, and writes nothing.
        """
        for repo in repos:
            git_dir = self.root / repo / ".git"
            if (
                git_dir.is_dir()
                and self.command(["test", "-w", str(git_dir)], owner=True).returncode
            ):
                self.say(f"clone={repo} not refreshed, not writable")

    def clones(self, repos: list[str]) -> None:
        self.plan_owner(repos)
        self.restore_cut_history(repos)
        self.reconcile_lab_mirrors()

        def fetch() -> dict[str, str]:
            unrefreshed: dict[str, str] = {}
            for repo in repos:
                clone = self.root / repo
                try:
                    # The lock the repair takes: the two never run over each other.
                    with (
                        self._sync_lock(clone)
                        if (clone / ".git").is_dir()
                        else nullcontext()
                    ):
                        self.git(
                            clone,
                            "fetch",
                            "--quiet",
                            "--prune",
                            "origin",
                            self.request.branch,
                            owner=True,
                        )
                except TimeoutError:
                    unrefreshed[repo] = "the clone's sync lock stayed held"
                except OSError as exc:
                    unrefreshed[repo] = str(exc)
            return unrefreshed

        fetch()
        before = {
            repo: self.git(self.root / repo, "rev-parse", "HEAD") for repo in repos
        }
        delegate = Path(
            self.request.clone_delegate
            or self.scripts / "runtime_build/reconcile_deploy_clones.sh"
        )
        if self.request.mode == "repair":
            if not delegate.is_file():
                self.facts.append(
                    ModelSurfaceUncoveredFact(
                        surface="clone-surface", delegate=str(delegate), layer="clone"
                    )
                )
            else:
                self.step(
                    "clone delegate",
                    [
                        "env",
                        f"OMNI_HOME={self.root}",
                        f"RECONCILE_BRANCH={self.request.branch}",
                        "bash",
                        str(delegate),
                    ],
                    owner=True,
                )
        for repo, why in fetch().items():
            line = f"REFUSED refresh: clone={repo}; not refreshed: {why}"
            self.say(line)
            self.facts.append(
                ModelSurfaceUnhealthyFact(surface=f"refresh:{repo}", reason=line)
            )
        if self.request.mode == "check":
            self._name_unwritable(repos)
        for repo in repos:
            clone = self.root / repo
            health = self.verify("clone-health", "--clone", str(clone))
            if health.returncode == 0:
                self.movement(
                    f"clone:{repo}",
                    before[repo],
                    self.git(clone, "rev-parse", "HEAD"),
                    self.git(clone, "rev-parse", f"origin/{self.request.branch}"),
                )
            else:
                cells = health.stdout.strip().split("\t", 2)
                self.facts.append(
                    ModelSurfaceUnhealthyFact(
                        surface=f"clone:{repo}",
                        reason=cells[2]
                        if len(cells) > 2
                        else "clone is not checkout-capable",
                    )
                )
            if self.evaluate((self.facts[-1],)).failures:
                args = [
                    "clone-refusal",
                    "--clone",
                    str(clone),
                    "--repo",
                    repo,
                    "--state-dir",
                    str(self.root / ".onex_state"),
                    "--lock-age-s",
                    str(self.request.step_timeout_s),
                ]
                if self.request.mode == "repair":
                    args.append("--record")
                explanation = self.verify(*args, owner=True)
                for line in explanation.stdout.splitlines():
                    tag, _, text = line.partition("\t")
                    if tag == "lock":
                        described = describe_lock_line(text, self.clone_lock_policy())
                        if described is not None:
                            self.say(f"    {described}")
                        continue
                    self.say(f"    {text}")
                    if tag == "owner" and not self.facts[-1].owner:
                        self.facts[-1] = self.facts[-1].model_copy(
                            update={"owner": text.removeprefix("owner: ")}
                        )

    @staticmethod
    def site_packages(venv: Path) -> Path | None:
        return next(
            (p for p in sorted(venv.glob("lib/python*/site-packages")) if p.is_dir()),
            None,
        )

    @staticmethod
    def version(sp: Path | None, name: str) -> str:
        if sp is None:
            return ""
        dist = next(
            (
                p
                for p in sorted(sp.glob(f"{name.replace('-', '_')}-*.dist-info"))
                if p.is_dir()
            ),
            None,
        )
        return dist.name.removesuffix(".dist-info").rsplit("-", 1)[-1] if dist else ""

    def commit(self, sp: Path | None) -> str:
        if sp is None:
            return ""
        result = self.verify(
            "observe", "--site-packages", str(sp), "--commit-dist", "omnimarket"
        )
        try:
            observed = json.loads(result.stdout)
            return str(observed.get("commits", {}).get("omnimarket") or "")
        except (ValueError, AttributeError):
            return ""

    def passed_through(self, clone: Path, observed: str, start: str, now: str) -> bool:
        """Whether ``observed`` is a HEAD the clone held during this run.

        True when it lies on the fast-forward from ``start`` to ``now``: ``start``
        is an ancestor of it (or it), and it is an ancestor of ``now`` (or it).
        A commit the clone never held, such as one left by a delegate that
        installed nothing, is not on that path.
        """
        if not (observed and start and now):
            return False

        def ancestor(older: str, newer: str) -> bool:
            if older == newer:
                return True
            return (
                self.command(
                    [
                        "git",
                        "-C",
                        str(clone),
                        "merge-base",
                        "--is-ancestor",
                        older,
                        newer,
                    ]
                ).returncode
                == 0
            )

        return ancestor(start, observed) and ancestor(observed, now)

    def declared_branch_commit(self) -> str | None:
        """Commit of the live declared branch install, or None.

        The reader ships with omnibase_infra releases after 0.38.107, so it is imported here rather than at module
        load: with an older release this node still imports, and judges the venv against the clone head.
        """
        reader = "omnibase_infra.handlers.venv_atomic_install.dispatch_branch_install"
        try:
            from omnibase_infra.handlers.venv_atomic_install.dispatch_branch_install import (
                read_live,
            )
        except ModuleNotFoundError as exc:
            if exc.name != reader:
                raise
            self.say(
                f"venv:omnimarket: the installed omnibase_infra has no {reader}; judged against the clone head"
            )
            return None
        declared, _ = read_live(
            self.root, int(time.time()), self.request.step_timeout_s
        )
        return None if declared is None else declared.commit

    def venvs(self, governed: list[str]) -> Path | None:
        venv = Path(self.request.dispatch_venv or self.root / ".onex-dispatch-venv")
        sp = self.site_packages(venv)
        if sp is None:
            self.facts.append(
                ModelSurfaceIndeterminateFact(
                    surface="venv:dispatch", detail=f"no site-packages under {venv}"
                )
            )
        args = ["lock-targets", "--lock", str(self.root / "omnibase_infra/uv.lock")]
        for name in governed:
            args += ["--dist", name]
        targets = self.verify(*args)
        try:
            pins: dict[str, str] = json.loads(targets.stdout)
        except ValueError:
            pins = {}
        before = {name: self.version(sp, name) for name in governed}
        before_commit = self.commit(sp)
        market = self.root / "omnimarket"
        # The clone-sync timer fast-forwards the clone while the delegate runs, so
        # the head the delegate installed from can be any commit the clone passed
        # through during the run, not the head read afterwards.
        head_at_start = (
            self.git(market, "rev-parse", "HEAD") if (market / ".git").is_dir() else ""
        )
        delegate = Path(
            self.request.venv_delegate or self.scripts / "reconcile-workspace-venvs.sh"
        )
        if self.request.mode == "repair":
            if not delegate.is_file():
                self.facts.append(
                    ModelSurfaceUncoveredFact(
                        surface="venv-surface", delegate=str(delegate), layer="venv"
                    )
                )
            else:
                self.step(
                    "venv delegate",
                    [
                        "bash",
                        str(delegate),
                        "--omni-home",
                        str(self.root),
                        "--branch",
                        self.request.branch,
                    ],
                )
                sp = self.site_packages(venv)
        if sp:
            for name in governed:
                if pins.get(name):
                    self.movement(
                        f"venv:{name}", before[name], self.version(sp, name), pins[name]
                    )
            if (market / ".git").is_dir():
                observed = self.commit(sp)
                head_now = self.git(market, "rev-parse", "HEAD")
                target = (
                    observed
                    if self.passed_through(market, observed, head_at_start, head_now)
                    else head_now
                )
                # A live declared branch install is the venv tool's own pin target (OMN-27896), so it is this
                # reconcile's target too. Expired, merged or unreadable declarations leave the clone head.
                declared = self.declared_branch_commit()
                if declared is not None:
                    target = declared
                self.movement("venv:omnimarket", before_commit, observed, target)
        if sp is not None:
            lock_fact = venv_build_lock_fact(
                venv, sp, self.root / "omnibase_infra/uv.lock"
            )
            if lock_fact is None:
                self.say(
                    f"venv:build-lock: no .built-from marker in {venv}; the lock check was skipped"
                )
            else:
                self.facts.append(lock_fact)
            floor_fact = venv_floor_fact(sp, market / "pyproject.toml")
            if floor_fact is not None:
                self.facts.append(floor_fact)
        gate = self.root / "omnibase_infra/.venv"
        gate_sp = self.site_packages(gate)
        if gate_sp:
            provider = next(iter(sorted(gate_sp.glob("omnimarket-*.dist-info"))), None)
            self.facts.append(
                ModelGatePurityFact(
                    gate_venv=str(gate),
                    dispatch_venv=str(venv),
                    provider=provider.name if provider and provider.is_dir() else "",
                )
            )
        return sp

    @staticmethod
    def replace_dangling_shadow(shadow: Path, wrapper: Path) -> tuple[str, str]:
        """Move a dangling ``onex`` symlink aside and link the wrapper in its place (OMN-22146).

        bash skips a symlink whose target is gone, so a dangling ``~/.local/bin/onex`` makes the
        bare name fall through to the next PATH entry, which may be a stale console script
        that cannot import ``omnibase_core``. Returns ``(moved path, error)``;
        the error names a rename or link that failed, or a wrapper that is not a file (nothing
        is moved then, so the shadow stays visible instead of leaving an empty slot).
        """
        if not wrapper.is_file():
            return "", f"{wrapper} is not a file, so there is nothing to link"
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        moved = shadow.with_name(f"{shadow.name}.shadowed-{stamp}")
        serial = 1
        while moved.exists() or moved.is_symlink():
            serial += 1
            moved = shadow.with_name(f"{shadow.name}.shadowed-{stamp}-{serial}")
        try:
            shadow.rename(moved)
        except OSError as exc:
            return "", str(exc)
        try:
            shadow.symlink_to(wrapper)
        except OSError as exc:
            return str(moved), str(exc)
        if shadow.resolve() != wrapper.resolve():
            return str(moved), f"{shadow} does not resolve to {wrapper} after linking"
        return str(moved), ""

    def absent_shadow_fact(self, shadow: Path, wrapper: Path) -> ModelPathShadowFact:
        """Create the wrapper link in repair mode when ``~/.local/bin/onex`` is absent (OMN-26890).

        omnibase_core 0.47.85 removed the venv console script and nothing recreated the
        link, so the bare name resolved to no onex at all. Check mode only reports it.
        """
        link_error = ""
        if self.request.mode == "repair":
            try:
                shadow.parent.mkdir(parents=True, exist_ok=True)
                shadow.symlink_to(wrapper)
            except OSError as exc:
                link_error = str(exc)
        linked = shadow.is_symlink() and shadow.resolve() == wrapper.resolve()
        return ModelPathShadowFact(
            shadow=str(shadow),
            wrapper=str(wrapper),
            wrapper_resolved=str(wrapper.resolve()),
            is_symlink=shadow.is_symlink(),
            resolved=str(shadow.resolve()) if shadow.is_symlink() else "",
            points_to_wrapper=linked,
            is_absent=True,
            created=linked and self.request.mode == "repair",
            link_error=link_error,
        )

    def guards(self) -> None:
        home = self.env.get("HOME")
        if home:
            shadow, wrapper = Path(home) / ".local/bin/onex", self.scripts / "onex"
            if not (shadow.exists() or shadow.is_symlink()) and wrapper.is_file():
                self.facts.append(self.absent_shadow_fact(shadow, wrapper))
            elif shadow.exists() or shadow.is_symlink():
                is_symlink = shadow.is_symlink()
                # The old guard resolves paths only for a symlink. A regular
                # shadow must still be reported even if the wrapper cannot resolve.
                resolved = shadow.resolve() if is_symlink else shadow
                wrapper_resolved = wrapper.resolve() if is_symlink else wrapper
                is_dangling = is_symlink and not shadow.exists()
                # A live link to the dispatch venv's own console script: the wrapper
                # execs that exact script, so replacing the link loses nothing.
                dispatch_console = (
                    Path(
                        self.request.dispatch_venv or self.root / ".onex-dispatch-venv"
                    )
                    / "bin/onex"
                )
                is_dispatch_link = (
                    is_symlink
                    and not is_dangling
                    and dispatch_console.is_file()
                    and resolved == dispatch_console.resolve()
                    and resolved != wrapper_resolved
                )
                moved_to = link_error = ""
                if self.request.mode == "repair" and (is_dangling or is_dispatch_link):
                    moved_to, link_error = self.replace_dangling_shadow(shadow, wrapper)
                    if moved_to and not link_error:
                        wrapper_resolved = wrapper.resolve()
                        points_to_wrapper = shadow.resolve() == wrapper_resolved
                    else:
                        points_to_wrapper = False
                else:
                    points_to_wrapper = is_symlink and resolved == wrapper_resolved
                self.facts.append(
                    ModelPathShadowFact(
                        shadow=str(shadow),
                        wrapper=str(wrapper),
                        wrapper_resolved=str(wrapper_resolved),
                        is_symlink=is_symlink,
                        resolved=str(resolved),
                        points_to_wrapper=points_to_wrapper,
                        is_dangling=is_dangling,
                        is_dispatch_link=is_dispatch_link,
                        moved_to=moved_to,
                        link_error=link_error,
                    )
                )
        if not self.request.guard_delegate:
            return
        delegate = Path(self.request.guard_delegate)
        if not delegate.is_file():
            self.facts.append(
                ModelSurfaceIndeterminateFact(
                    surface="canonical-guard",
                    detail=f"guard delegate {delegate} is not a file",
                )
            )
            return
        args = [str(delegate)]
        result = self.command(["env", f"OMNI_HOME={self.root}", *args])
        if result.returncode not in {0, 3}:
            self.facts.append(
                ModelSurfaceIndeterminateFact(
                    surface="canonical-guard",
                    detail=f"onex-canonical-clone-install readback exited {result.returncode}: {result.stderr.strip()[:200]}",
                )
            )
            return
        live_dir, source_dir, checked, drifted = _parse_guard_readback(result.stdout)
        self.facts.append(
            ModelGuardFact(
                live_dir=live_dir,
                source_dir=source_dir,
                checked=checked,
                drifted=()
                if result.returncode == 0
                else drifted or ("readback reports action pending",),
            )
        )

    def restore_proven_floor(self, sp: Path | None) -> None:
        """Put the dispatch venv back on the floor's commit when a repair could not stamp.

        The venv delegate installs the clone head, so a repair moves the venv off the
        commit the floor names before the dispatch premise is judged. When the premise
        then fails, the floor is retained and the venv stays on a commit nothing proved,
        which the wrapper reads as below the floor and refuses to mint evidence on until
        a later run happens to stamp (OMN-19998). A repair therefore ends on the floor
        or on a new stamp, never between them.
        """
        floor = self.root / ".onex-workspace-floor.json"
        try:
            proven = str(json.loads(floor.read_text()).get("omnimarket_commit") or "")
        except (OSError, ValueError, AttributeError):
            return
        installed = self.commit(sp)
        if not proven or not installed or installed == proven:
            return
        delegate = Path(
            self.request.venv_delegate or self.scripts / "reconcile-workspace-venvs.sh"
        )
        if not delegate.is_file():
            return
        self.say(
            f"dispatch premise unproven; restoring omnimarket {installed[:12]} -> "
            f"the floor's {proven[:12]}"
        )
        self.step(
            "venv restore",
            ["bash", str(delegate), "--omni-home", str(self.root), "--proven"],
        )
        venv = Path(self.request.dispatch_venv or self.root / ".onex-dispatch-venv")
        restored = self.commit(self.site_packages(venv))
        if restored != proven:
            self.say(
                f"WARNING: the restore left omnimarket at {restored[:12] or 'none'}, "
                f"not the floor's {proven[:12]}."
            )

    def finish(self, governed: list[str], sp: Path | None) -> Literal[0, 2]:
        decisions = self.evaluate(tuple(self.facts))
        self.surfaces = list(decisions.surfaces)
        # Failed decisions carry the evaluator's remedy; select them for alert text only.
        failures = [s for s in self.surfaces if s.remedy]
        receipt = {
            "schema": self.receipt_schema,
            "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "mode": self.request.mode,
            "workspace_root": str(self.root),
            "branch": self.request.branch,
            "surfaces": [s.model_dump() for s in self.surfaces],
            "failures": decisions.failures,
            "dispatch_premise_failures": decisions.dispatch_premise_failures,
        }
        # Keep each surface on one line and key order intact for the shell floor reader.
        header = json.dumps(
            {k: v for k, v in receipt.items() if k != "surfaces"}, indent=2
        )
        text = (
            header[:-2]
            + ',\n  "surfaces": [\n'
            + ",\n".join("    " + json.dumps(s.model_dump()) for s in self.surfaces)
            + "\n  ]\n}\n"
        )

        path = self.receipt_path()
        if (
            path
            and self.command(
                ["tee", path], owner=True, input_text=text, discard_stdout=True
            ).returncode
        ):
            self.say(f"WARNING: could not write receipt to {path}")
        if decisions.stamp_floor:
            args = [
                "floor",
                "--output",
                str(self.root / ".onex-workspace-floor.json"),
                "--omni-home",
                str(self.root),
            ]
            for name in governed:
                version = self.version(sp, name)
                if version:
                    args += ["--distribution", f"{name.replace('-', '_')}={version}"]
            commit = self.commit(sp)
            if commit:
                args += ["--omnimarket-commit", commit]
            if "--distribution" in args or commit:
                self.floor_stamped = self.verify(*args, owner=True).returncode == 0
            else:
                self.say("WARNING: nothing observable to stamp; floor left untouched.")
        elif self.request.mode == "repair":
            self.restore_proven_floor(sp)
        for surface in self.surfaces:
            self.say(f"  {surface.surface}: {surface.verdict} ({surface.detail})")
        for line in decisions.verdict_lines:
            self.say(line)
        if decisions.failures:
            try:
                if self.request.alert_command:
                    self.alerted = True
                    self.command(
                        [
                            *shlex.split(self.request.alert_command),
                            "\n".join(
                                f"{s.surface}: {s.verdict} — {s.detail}"
                                for s in failures
                            )
                            + (f"\nreceipt: {path}" if path else "")
                            + f"\nhost root: {self.root}",
                        ]
                    )
                elif self.env.get("SLACK_CHANNEL_ID"):
                    self.alerted = True
                    message = "\n".join(
                        f"{s.surface}: {s.verdict} — {s.detail}" for s in failures
                    )
                    try:
                        self.publisher.publish(
                            self.slack_topic,
                            ModelHostReconcileSlackCommand(
                                channel=self.env["SLACK_CHANNEL_ID"],
                                text=(
                                    f"*OmniNode workspace reconcile FAILED* ({self.host})\n"
                                    f"{message}\n"
                                    + (f"receipt: {path}\n" if path else "")
                                    + f"host root: {self.root}"
                                ),
                                idempotency_key=(
                                    f"host-reconcile|{self.host}|{self.request.correlation_id}"
                                ),
                                correlation_id=self.request.correlation_id,
                            ),
                        )
                    except Exception as exc:
                        self.say(f"WARNING: could not publish Slack command: {exc}")
            except (OSError, ValueError):
                # Alert delivery is best effort, as in the historical scheduler.
                pass
        return decisions.exit_code

    def rerender(self, unit: str) -> bool:
        """Re-render one installed unit onto the canonical clone through the registry-units installer node."""
        request = trees.rerender_request(
            self.root,
            unit,
            home=str(Path.home()),
        )
        done = self.command(
            [sys.executable, "-m", _INSTALLER_MODULE],
            input_text=request.model_dump_json(),
        )
        if done.returncode:
            self.say(
                f"pinned tree {unit}: re-render exited {done.returncode}: "
                f"{trees.installer_reason(done.stdout, done.stderr)[-300:] or 'no reason given'}"
            )
        return done.returncode == 0

    def pinned_tree_pass(self) -> None:
        """Read each unit that runs a tree other than the canonical clone; re-render the ones nothing holds."""
        repair = self.request.mode != "check"
        canonical = self.root / "omnimarket"

        def git(
            *args: str, input_text: str | None = None
        ) -> subprocess.CompletedProcess[str]:
            return self.command(
                ["git", "-C", str(canonical), *args], input_text=input_text
            )

        for tree in trees.pinned_trees(self.root, self.env.get("HOME")):
            revision, behind, dirty = "", None, False
            facts = None
            head = self.command(["git", "-C", str(tree.project), "rev-parse", "HEAD"])
            if tree.readable and head.returncode == 0:
                revision = head.stdout.strip()
                status = self.command(
                    ["git", "-C", str(tree.project), "status", "--porcelain"]
                )
                dirty = status.returncode != 0 or bool(status.stdout.strip())
                count = self.command(
                    [
                        "git",
                        "-C",
                        str(tree.project),
                        "rev-list",
                        "--count",
                        f"HEAD..origin/{self.request.branch}",
                    ]
                )
                if count.returncode == 0 and count.stdout.strip().isdigit():
                    behind = int(count.stdout.strip())
                # A branch checkout's own origin refs are frozen at install; the canonical clone's are current.
                facts = trees.branch_facts(
                    git, revision, f"origin/{self.request.branch}"
                )
                if facts is not None:
                    behind = len(facts.lacks)
            else:
                tree = replace(tree, readable=False)
            action = trees.decide(
                tree,
                dirty=dirty,
                now=datetime.now(UTC),
                repair=False,
                rendered=False,
                merged=bool(facts and facts.merged),
            )
            if action == "stale" and repair:
                action = trees.decide(
                    tree,
                    dirty=dirty,
                    now=datetime.now(UTC),
                    repair=True,
                    rendered=self.rerender(tree.unit),
                    merged=bool(facts and facts.merged),
                )
            row = ModelPinnedTreeRow(
                unit=tree.unit,
                revision=revision,
                behind_dev=behind,
                action=action,
                checkout=str(tree.project),
                merged=facts.merged if facts else None,
                lacks=facts.lacks[:20] if facts else (),
            )
            self.pinned.append(row)
            self.say(
                f"pinned tree {row.unit}: revision={row.revision or 'unreadable'} "
                f"behind_dev={row.behind_dev} action={row.action}"
            )
            if row.action != "rerendered":
                self.say(trees.drift_line(tree, revision, facts, row.action))

    def unit_sweep_pass(self) -> None:
        """Compare every registry unit on every lab host, from the one host the contract names (OMN-28581).

        It never changes the run's verdict or exit code: a pass that cannot run says so. Check mode
        installs nothing and sends nothing.
        """
        try:
            text = contract_text()
            policy, _ = load_policy(text)
            targets, sweeper, roots = host_unit_targets(policy, self.env)
            names = (self.host, self.env.get("ONEX_LEDGER_HOST_NAME", ""))
            if not any(t.name == sweeper and is_this_host(t, names) for t in targets):
                self.say(f"unit sweep: {sweeper or 'no host'} sweeps, not this host")
                return
            reach, note = read_reach(self.env)
            if note:
                self.say(f"unit sweep: {note}; nothing is installed on any host")
            self.say(
                "unit sweep ordered steps, only reported: "
                + ",".join(policy.carries_other_work.get("ordered_steps", ()))
            )
            head = self.command(
                ["git", "-C", str(self.root / "omnimarket"), "rev-parse", "HEAD"]
            )
            _, units = load_policy(text)

            def append(row: str) -> str:
                if not self.request.ledger_append_command.strip():
                    return "no ledger append command"
                why = append_friction(
                    append_command=self.request.ledger_append_command,
                    host=self.host,
                    row=row,
                )
                return why or ""

            sweep = HostUnitsSweep(
                text=text,
                root=self.root,
                run=run_bounded,
                local_command=[sys.executable, "-m", _UNITS_MODULE],
                local_names=names,
                roots=roots or (str(self.root),),
                reach=reach,
                reach_note=note,
                revision=head.stdout.strip() if head.returncode == 0 else "",
            )
            repair = self.request.mode != "check"
            for report in sweep.sweep(targets, repair=repair):
                self.say(
                    f"unit sweep {report.host}: compared={report.compared}/{report.declared} "
                    f"differs={len(report.differs)} installed={len(report.installed)} "
                    f"unread={len(report.unread)}"
                    + (f" missing={len(report.missing)}" if report.missing else "")
                )
                undelivered: list[str] = []
                if repair:
                    self.install_failures += len(report.failures)
                    # A clean host is passed on too: it forgets the alarms already sent.
                    undelivered = send_failure_alarms(
                        self.root,
                        report,
                        units=units,
                        report_to=policy.report_to,
                        digest=contract_digest(text),
                        at=datetime.now(UTC),
                        append=append,
                    )
                if not (report.needs_report or report.missing):
                    continue
                row_text = message_row(
                    report, to=policy.report_to, at=datetime.now(UTC)
                )
                if not repair:
                    self.say(f"unit sweep report: {row_text}")
                    continue
                failed = append(row_text)
                for why in (*undelivered, *([failed] if failed else [])):
                    self.sweep_fault = True
                    self.say(
                        f"WARNING: unit sweep MSG for {report.host} not written: {why}"
                    )
        except (OSError, ValueError, KeyError) as exc:
            self.sweep_fault = True
            self.say(f"WARNING: unit sweep not run: {type(exc).__name__}: {exc}")

    def required_input_pass(self) -> None:
        """Refuse by name, before its next run, each installed unit that lacks a required input (OMN-27963)."""
        home = self.env.get("HOME", "")
        if not home:
            self.say("WARNING: HOME is unset; installed unit inputs were not read")
            return
        for unit, names in units_missing_inputs(self.root, Path(home)):
            self.missing_inputs.append(unit)
            self.say(
                f"REFUSED MISSING-INPUT unit={unit} names={','.join(names)}: the installed unit lacks a required "
                "input and its next run will refuse; install it again with the input declared"
            )

    def run_pinned_trees(self) -> ModelHostReconcileRunResult:
        """The pinned tree pass alone, for a host whose scheduled reconciler runs another command.

        It never takes the host lock, so it cannot make that reconciler skip its run; while a live
        reconcile holds the lock it changes nothing (exit 4). The installer locks each unit itself.
        """
        code: Literal[0, 2, 3, 4] = 0
        try:
            self.report_holder()
            self.pinned_tree_pass()
            self.required_input_pass()
            if self.missing_inputs:
                code = 2
        except ReconcileStopError as exc:
            self.say(exc.detail)
            code = 4 if exc.code == 4 else 3
        except (OSError, ValueError) as exc:
            self.say(f"INDETERMINATE: {exc}")
            code = 3
        finally:
            self.stop_child()
        return ModelHostReconcileRunResult(
            exit_code=code,
            host=self.host,
            correlation_id=self.request.correlation_id,
            surfaces=(),
            diagnostics=tuple(self.diagnostics),
            floor_stamped=False,
            pinned_trees=tuple(self.pinned),
        )

    def run_unit_sweep(self) -> ModelHostReconcileRunResult:
        """The unit sweep alone, for its own timer (OMN-28581).

        Exit 2: an install failed. Exit 3: the sweep or one of its messages did not get through, which is
        never counted as no work. Exit 4: a live reconcile holds the host lock; nothing was done.
        """
        code: Literal[0, 2, 3, 4] = 0
        try:
            self.report_holder()
            self.unit_sweep_pass()
            if self.sweep_fault:
                code = 3
            elif self.install_failures:
                code = 2
        except ReconcileStopError as exc:
            self.say(exc.detail)
            code = 4 if exc.code == 4 else 3
        except (OSError, ValueError) as exc:
            self.say(f"INDETERMINATE: {exc}")
            code = 3
        finally:
            self.stop_child()
        return ModelHostReconcileRunResult(
            exit_code=code,
            host=self.host,
            correlation_id=self.request.correlation_id,
            surfaces=(),
            diagnostics=tuple(self.diagnostics),
            floor_stamped=False,
        )

    def run(self) -> ModelHostReconcileRunResult:
        try:
            repos, governed = self.setup()
            if self.request.mode == "check":
                self.report_holder()
            else:
                self.acquire()
            self.plan_owner(
                sorted(
                    {
                        *[
                            repo
                            for repo in repos
                            if (self.root / repo / ".git").exists()
                        ],
                        *[
                            repo
                            for repo in load_retirement_policy().retired_repositories
                            if (self.root / repo / ".git").is_dir()
                            and not (self.root / repo).is_symlink()
                        ],
                    }
                )
            )
            retired = self.retire_repositories()
            repos = [repo for repo in repos if repo not in retired]
            present = [repo for repo in repos if (self.root / repo / ".git").exists()]
            self.say(
                f"surfaces under {self.root} (branch {self.request.branch}): clones={len(present)}"
            )
            self.clones(present)
            sp = self.venvs(governed)
            self.guards()
            self.pinned_tree_pass()
            self.required_input_pass()
            # Before finish, so the verdict lines stay the last diagnostics.
            self.unit_sweep_pass()
            code: Literal[0, 2, 3, 4, 5, 6] = self.finish(governed, sp)
            if self.missing_inputs and code == 0:
                code = 2
        except (OSError, ValueError, SyntaxError, yaml.YAMLError) as exc:
            self.record_partial_decisions()
            self.say(f"INDETERMINATE: {exc}")
            code = 3
        except ReconcileStopError as exc:
            self.record_partial_decisions()
            self.say(exc.detail)
            code = exc.code
        finally:
            self.stop_child()
            if self.acquired:
                shutil.rmtree(self.lock)
        return ModelHostReconcileRunResult(
            exit_code=code,
            host=self.host,
            correlation_id=self.request.correlation_id,
            surfaces=tuple(self.surfaces),
            diagnostics=trees.downgrade_verdict(
                self.diagnostics, self.pinned, self.missing_inputs
            ),
            floor_stamped=self.floor_stamped,
            pinned_trees=tuple(self.pinned),
        )

    def record_partial_decisions(self) -> None:
        if self.facts and not self.surfaces:
            self.surfaces = list(self.evaluate(tuple(self.facts)).surfaces)
            for surface in self.surfaces:
                self.say(f"  {surface.surface}: {surface.verdict} ({surface.detail})")
