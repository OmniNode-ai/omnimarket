# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the declared root-owned files of a Linux pool host, byte for byte, and take them away again.

The units are data: an overlay directory holds ``units.yaml`` and the payload files. A unit names the hosts it may
install on, each file's destination, mode and sha256, and its kind. This handler never edits a payload: the bytes it
writes are the payload's bytes (with the host interface filled in where the unit says ``render: interface``), and a
rendered byte string whose sha256 differs from the declared pin is refused before anything is written.

``systemd-system-service``: script and unit files, ``systemctl daemon-reload`` when a unit file changed, then enable and
restart. ``sshd-dropin``: the file is placed, ``sshd -t`` validates the whole configuration, and a failed check puts the
previous bytes (or absence) back before anything is reloaded; the reload is ``systemctl reload``, never a restart, so
the sessions already open stay. A request whose installed files already match writes and reloads nothing.

A declared service that runs outside the slice systemd now reads for it is not restarted: with ``KillMode=process``
the stopped unit's children keep its old cgroup, systemd keeps a cgroup that holds processes, and a restart starts the
service there again (measured on systemd 255, OMN-28167). It is stopped, the processes left behind are moved into a
transient scope of the slice they are in, and it is started; it is started whatever the move did, and an install that
leaves it outside its slice fails with ``slice-not-applied``. ``status`` fails while it runs outside its slice.

``systemd-system-slice``: the slice's unit file is written, ``daemon-reload`` runs when it changed, the slice is started
and its limits are read back with ``systemctl show`` through the injected runner; a limit the contract requires bounded
that reads the contract's unbounded value, or one it requires zero that is not 0, fails the install with
``slice-limit-unapplied``. Uninstall stops the slice, removes the file and reloads, so the pool returns to the host
default.

``render: values`` fills every ``__NAME__`` placeholder in a payload from the entry's ``values`` map; a placeholder with
no value, or a value with no placeholder, is refused. The ``__GPU_MEMORY_UTILIZATION__`` placeholder is computed from the
unit's ``gpu_budget`` measurements. A unit that declares ``serving: true`` must have a ``Restart=`` line in its systemd
unit file whose value is in the contract's ``restart_policies``; this check runs before the sha256 pin check.
A unit that declares ``card_memory`` is refused, before anything is written, when its GPU cannot hold the declared
size of every unit placed on it plus what undeclared processes hold there (``card-over-budget``).
A file entry may carry its payload inline via ``content`` instead of a ``source`` file name; the bytes are the UTF-8
encoding of that string and the same rendering, pin and serving checks apply.

A file entry may also name ``secrets``, a mapping from placeholder name to the store folder and key that fills it: at
plan time every ``__SECRET_<NAME>__`` placeholder is replaced by the value the secret store resolves, which is never
printed and never reaches a result field. The sha256 pin of such a file is the pin of its template BEFORE the secret
is filled, and a secret file's content and digest are withheld from the dry-run output, the install log and the
result. ``nut-config`` places its files directly under ``/etc/nut/`` in group ``nut``; a unit's ``active_services``
must all be active before an install counts as a success. The host's low-battery limits are read from the settings store
and added to ``ups.conf`` after its pin is checked; a host with no limits there is refused before anything is written. A GPU's power limit in ``gpu-power-caps.service``
is read from the store the same way, by host and card name, after the file's pin is checked; a card with no limit there
is refused before anything is written, and a number the units file carries for it is never installed.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import functools
import glob
import grp
import hashlib
import math
import os
import platform
import re
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.gpu_power_limits import (
    POWER_LIMITS_OVERLAY_ID,
    PowerLimitsReader,
    read_power_limits,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.model_net_units_overlay import (
    ModelNetUnitDeclaration,
    ModelNetUnitsOverlay,
)
from omnimarket.models.secret_store.model_secret_store_overlay import (
    ModelSecretStoreOverlay,
)
from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_net_units import (
    ModelBinaryReading,
    ModelGpuBudget,
    ModelHostCapabilityReadback,
    ModelNetUnitsRequest,
    ModelNetUnitsResult,
)
from omnimarket.nodes.node_host_installer_net_units.models.model_nut_low_battery import (
    ModelNutLowBatteryOverlay,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)

NODE_DIR = Path(__file__).resolve().parents[1]
INTERFACE_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,15}$")

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
SecretReader = Callable[[str, str], str]
LowBatteryReader = Callable[[], ModelNutLowBatteryOverlay]
#: The settings store's record of each host's low-battery limits, and their only home.
LOW_BATTERY_OVERLAY_ID = "nut_ups_limits"


#: The return code of a command that did not run or did not end within our wait.
COMMAND_NOT_FINISHED = 127


def run_command(argv: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, check=False, timeout=120
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(argv, COMMAND_NOT_FINISHED, "", str(exc))


def load_contract(contract_path: Path | None = None) -> dict[str, Any]:
    document = yaml.safe_load(
        (contract_path or NODE_DIR / "contract.yaml").read_text(encoding="utf-8")
    )
    return dict(document)


class SecretUnavailableError(Exception):
    """The secret store did not resolve a secret; ``outcome`` is the store's typed outcome, never a value."""

    def __init__(self, outcome: str) -> None:
        super().__init__(outcome)
        self.outcome = outcome


def resolve_secret(
    folder: str,
    key: str,
    *,
    store_overlay: ModelSecretStoreOverlay | None = None,
    store_handler: HandlerSecretStore | None = None,
) -> str:
    """Read one secret from the store at plan time; anything but a resolved value raises SecretUnavailableError.

    ``store_overlay`` is the ``secret_store`` block of the units document (the store addressing and the identity's
    references); with none, the machine's own overlay is read, and a machine with no block answers ``not_configured``.
    """
    handler = store_handler or HandlerSecretStore(overlay=store_overlay)
    result = asyncio.run(
        handler.handle(
            ModelSecretStoreRequest(
                operation=EnumSecretStoreOperation.RESOLVE, folder=folder, key=key
            )
        )
    )
    if result.outcome is EnumSecretStoreOutcome.RESOLVED and result.value is not None:
        return result.value.get_secret_value()
    raise SecretUnavailableError(outcome=str(result.outcome.value))


def read_low_battery() -> ModelNutLowBatteryOverlay:
    """The low-battery limits, from the settings store only.

    The store is the one this process declares, else the store's snapshot topic, as ``onex settings get`` reads it.
    """
    from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
        live_store_document,
    )

    store = declared_store_from_inputs(LOW_BATTERY_OVERLAY_ID)
    return load_store_setting(
        LOW_BATTERY_OVERLAY_ID,
        ModelNutLowBatteryOverlay,
        explicit=live_store_document(LOW_BATTERY_OVERLAY_ID) if store is None else None,
        store=store,
    )


class RefusalError(Exception):
    """A request this node declines, with the typed reason the result carries."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass
class FilePlan:
    destination: str
    path: Path
    mode: int
    data: bytes = b""
    installed: bytes | None = None
    installed_mode: int | None = None
    pinned: bool = False
    rendered: bool = False
    is_unit_file: bool = False
    group: str = "root"
    secret: bool = False
    is_dropin: bool = False

    @property
    def state(self) -> str:
        if self.installed is None:
            return "absent"
        if self.installed != self.data:
            return "differs"
        if self.installed_mode != self.mode:
            return "mode"
        return "identical"

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.data).hexdigest()


@dataclass
class UnitPlan:
    name: str
    kind: str
    service: str
    slice: str = ""
    restart: str = ""
    files: list[FilePlan] = field(default_factory=list)
    interface: str = ""
    rendered: str = ""
    serving: bool = False
    gpu_budget: dict[str, Any] | None = None
    gpu_fraction: str = ""
    active_services: list[str] = field(default_factory=list)
    package: str = ""
    binaries: list[str] = field(default_factory=list)
    keeps_running: bool = False


@dataclass(frozen=True)
class OutsideSlice:
    """A service holding processes in a cgroup that is not under the slice systemd reads for it."""

    service: str
    slice_name: str
    cgroup: str
    parent: str

    def describe(self) -> str:
        return (
            f"{self.service} runs in {self.cgroup}, outside its slice {self.slice_name}"
        )


class HandlerNetUnits:
    """``handle(request) -> result``. ``run`` runs one command; tests inject it, the host side, the platform and the
    secret reader."""

    def __init__(
        self,
        run: Runner = run_command,
        system: Callable[[], str] = platform.system,
        sudo: list[str] | None = None,
        fs_root: Path = Path("/"),
        contract: dict[str, Any] | None = None,
        secret_reader: SecretReader | None = None,
        sleep: Callable[[float], None] = time.sleep,
        low_battery_reader: LowBatteryReader = read_low_battery,
        power_limits_reader: PowerLimitsReader = read_power_limits,
    ) -> None:
        self.run = run
        self.sleep = sleep
        self.system = system
        self.sudo = (
            sudo if sudo is not None else ([] if os.geteuid() == 0 else ["sudo", "-n"])
        )
        self.fs_root = fs_root
        self.contract = contract if contract is not None else load_contract()
        self.secret_reader = secret_reader
        self.low_battery_reader = low_battery_reader
        self.power_limits_reader = power_limits_reader
        self.secret_store: ModelSecretStoreOverlay | None = None
        self.overlay_units: dict[str, ModelNetUnitDeclaration] = {}

    # ------------------------------------------------------------------ entry

    def handle(self, request: ModelNetUnitsRequest) -> ModelNetUnitsResult:
        try:
            platforms = self.contract["platforms"]
            declared = platforms.get(self.system())
            if declared is None:
                raise RefusalError(
                    "platform-not-linux",
                    f"this node does not act on this platform; this host is {self.system()}",
                )
            unit = self.declared_unit(request, str(declared))
            if declared == "darwin":
                return self.mac_power(request, unit)
            plan = self.plan(request, unit)
            if plan.package:
                return self.package_unit(request, plan)
            if request.mode == "status":
                return self.status(request, plan)
            if request.mode == "uninstall":
                return self.uninstall(request, plan)
            self.check_card(request)
            if request.mode == "dry-run":
                return self.dry_run(request, plan)
            return self.install(request, plan)
        except RefusalError as refusal:
            return self.result(
                request,
                2,
                status="refused",
                reason=refusal.reason,
                error=f"{refusal}\n",
            )
        except (OSError, ValueError, yaml.YAMLError) as exc:
            return self.result(request, 1, error=f"{exc}\n")

    # ------------------------------------------------------------------ declaration

    def declared_unit(
        self, request: ModelNetUnitsRequest, platform_name: str
    ) -> dict[str, Any]:
        overlay = Path(request.overlay_root)
        name = request.units_file or str(self.contract["overlay"]["units_file"])
        if "/" in name or name in ("..", "."):
            raise RefusalError(
                "units-file-not-allowed",
                f"units_file {name!r} is not a plain file name",
            )
        units_file = overlay / name
        try:
            document = yaml.safe_load(units_file.read_text(encoding="utf-8")) or {}
        except OSError as exc:
            raise RefusalError("overlay-unreadable", f"{units_file}: {exc}") from exc
        if document.get("schema") != self.contract["overlay"]["schema"]:
            raise RefusalError(
                "overlay-schema",
                f"{units_file}: schema must be {self.contract['overlay']['schema']}",
            )
        try:
            overlay_document = ModelNetUnitsOverlay.model_validate(document)
        except ValidationError as exc:
            paths = [
                ".".join(str(p) for p in err["loc"])
                for err in exc.errors(include_input=False)
            ]
            raise RefusalError("overlay-invalid", "; ".join(paths)) from exc
        self.secret_store = overlay_document.secret_store
        self.overlay_units = overlay_document.units
        unit = (document.get("units") or {}).get(request.unit)
        if unit is None:
            raise RefusalError(
                "unit-not-declared", f"{request.unit} is not declared in {units_file}"
            )
        if str(unit.get("platform")) != platform_name:
            raise RefusalError(
                "platform-not-linux",
                f"{request.unit} is not declared for platform {platform_name}",
            )
        if request.host_name not in [str(h) for h in unit.get("hosts") or []]:
            raise RefusalError(
                "host-not-declared",
                f"{request.unit} does not name host {request.host_name!r}; it installs only on {unit.get('hosts')}",
            )
        return dict(unit)

    def mac_power(
        self, request: ModelNetUnitsRequest, unit: dict[str, Any]
    ) -> ModelNetUnitsResult:
        """Apply one Mac power unit (OMN-28118): the kind names the settings and values, the overlay the hosts.

        A read needs no privilege. A write goes through ``sudo -n``, which never prompts: without the privilege the
        write fails and the result names the command an operator can type.
        """
        kind = str(unit.get("kind"))
        spec = (self.contract.get("unit_kinds") or {}).get(kind) or {}
        settings: dict[str, dict[str, Any]] = spec.get("power_settings") or {}
        if not settings:
            raise RefusalError(
                "kind-not-supported", f"{request.unit} has kind {kind!r}"
            )
        current = self.read_power(settings)
        unreported = sorted(name for name, value in current.items() if value is None)
        if unreported:
            raise RefusalError(
                "setting-not-reported",
                f"this host does not report {', '.join(unreported)}",
            )
        wanted_key = "revert_value" if request.mode == "uninstall" else "value"
        wanted = {name: int(rule[wanted_key]) for name, rule in settings.items()}
        todo = {n: v for n, v in wanted.items() if current[n] != v}
        out = "".join(
            f"unchanged {n} {v}\n" for n, v in wanted.items() if n not in todo
        )
        if request.mode == "status":
            out += "".join(f"not applied {n} {v}\n" for n, v in todo.items())
            return self.result(request, int(bool(todo)), out=out)
        if request.mode == "dry-run":
            out += "".join(f"would set {n} {v}\n" for n, v in todo.items())
            return self.result(request, 0, out=out, changed=bool(todo))
        rule = self.contract["mac_power"]
        for name, value in todo.items():
            argv = [str(rule["command"]), *rule["write_args"], name, str(value)]
            done = self.run([*self.sudo, *argv])
            if done.returncode:
                return self.result(
                    request,
                    1,
                    reason="setting-write-failed",
                    out=out,
                    error=f"{done.stderr.strip()}\nrun: sudo {' '.join(argv)}\n",
                )
            out += f"set {name} {value}\n"
        after = self.read_power(settings)
        wrong = sorted(n for n, v in wanted.items() if after[n] != v)
        if wrong:
            return self.result(
                request,
                1,
                reason="setting-not-applied",
                out=out,
                error=f"read back differs for {', '.join(wrong)}\n",
                changed=True,
            )
        return self.result(request, 0, out=out, changed=bool(todo))

    def read_power(self, settings: dict[str, dict[str, Any]]) -> dict[str, int | None]:
        """Each setting's current value; None when the host reports none and the contract gives no reading for that."""
        rule = self.contract["mac_power"]
        done = self.run([str(rule["command"]), *rule["read_args"]])
        if done.returncode:
            raise OSError(f"power settings unreadable: {done.stderr.strip()}")
        reported: dict[str, str] = {}
        for line in done.stdout.splitlines():
            words = line.split()
            if len(words) >= 2:
                reported[words[0]] = words[1]
        readings: dict[str, int | None] = {}
        for name, spec in settings.items():
            text = reported.get(str(spec["read_as"]))
            readings[name] = int(text) if text is not None else spec.get("absent_reads")
        return readings

    def plan(self, request: ModelNetUnitsRequest, unit: dict[str, Any]) -> UnitPlan:
        kind = str(unit.get("kind"))
        spec = (self.contract.get("unit_kinds") or {}).get(kind)
        if spec is None:
            raise RefusalError(
                "kind-not-supported", f"{request.unit} has kind {kind!r}"
            )
        service = str(unit.get("service") or "")
        if spec.get("needs_service") and not service:
            raise RefusalError(
                "service-not-declared", f"{request.unit} declares no service"
            )
        slice_name = str(unit.get("slice") or "")
        if spec.get("needs_slice") and not slice_name:
            raise RefusalError(
                "slice-not-declared", f"{request.unit} declares no slice"
            )
        plan = UnitPlan(
            name=request.unit,
            kind=kind,
            service=service,
            slice=slice_name,
            restart=str(spec.get("restarts_service") or ""),
            keeps_running=bool(spec.get("keeps_running")),
        )
        plan.serving = bool(unit.get("serving"))
        plan.gpu_budget = unit.get("gpu_budget")
        plan.active_services = [str(s) for s in unit.get("active_services") or []]
        if spec.get("needs_package"):
            self.check_package(request, unit, plan)
            return plan
        for entry in unit.get("files") or []:
            plan.files.append(self.file_plan(request, entry, spec, plan))
        if not plan.files:
            raise RefusalError("no-files", f"{request.unit} declares no files")
        if spec.get("needs_slice"):
            self.check_slice(request, plan, spec)
        return plan

    def check_card(self, request: ModelNetUnitsRequest) -> None:
        """Refuse a unit that declares card memory when its GPU cannot hold it (OMN-28167).

        The card's claim is the declared size of every unit this document places on it on this host, plus what
        processes of no such unit hold there now: a server that is declared nowhere still takes its share. Nothing is
        stopped or shrunk.
        """
        units = self.overlay_units
        wanted = units[request.unit].card_memory
        if wanted is None:
            return
        rule = self.contract["card"]
        total_gib: float | None = None
        uuids: dict[str, str] = {}
        for index, uuid_, total in self.card_readings(rule["cards_query"], 3):
            uuids[index] = uuids[uuid_] = uuid_
            if wanted.card in (index, uuid_):
                total_gib = float(total) / 1024
        if total_gib is None:
            raise RefusalError(
                "card-not-found", f"this host has no GPU {wanted.card!r}"
            )
        card = uuids[wanted.card]
        declared = {
            name: unit
            for name, unit in units.items()
            if request.host_name in unit.hosts
            and unit.card_memory
            and uuids.get(unit.card_memory.card) == card
        }
        services = {
            name
            for unit in declared.values()
            for name in (
                unit.service,
                *unit.active_services,
                *(Path(entry.destination).name for entry in unit.files),
            )
            if name.endswith(".service")
        }
        claims = {
            name: unit.card_memory.resident_gib
            for name, unit in declared.items()
            if unit.card_memory
        }
        for pid, uuid_, used in self.card_readings(rule["processes_query"], 3):
            if uuid_ != card:
                continue
            owner = self.process_unit(pid)
            if owner not in services:
                claims[owner] = claims.get(owner, 0.0) + float(used) / 1024
        claimed = sum(claims.values())
        if claimed > total_gib:
            shares = ", ".join(f"{name} {size:.1f}" for name, size in claims.items())
            raise RefusalError(
                "card-over-budget",
                f"{request.unit} does not fit GPU {wanted.card}: {claimed:.1f} GiB claimed of {total_gib:.1f} GiB"
                f" ({shares})",
            )

    def card_readings(self, argv: list[str], fields: int) -> list[list[str]]:
        done = self.run([str(part) for part in argv])
        rows = [
            [cell.strip() for cell in line.split(",")]
            for line in done.stdout.splitlines()
            if line.strip()
        ]
        if done.returncode or any(len(row) != fields for row in rows):
            raise RefusalError(
                "card-unreadable", f"{argv[0]} did not answer: {done.stderr.strip()}"
            )
        return rows

    def process_unit(self, pid: str) -> str:
        """The service whose cgroup holds the process, or ``pid <n>`` when no service does."""
        try:
            cgroups = (self.fs_root / "proc" / pid / "cgroup").read_text(
                encoding="utf-8"
            )
        except OSError:
            return f"pid {pid}"
        for part in reversed(cgroups.strip().split("/")):
            if part.endswith(".service"):
                return part
        return f"pid {pid}"

    def check_package(
        self, request: ModelNetUnitsRequest, unit: dict[str, Any], plan: UnitPlan
    ) -> None:
        """A `server-package` unit installs one package the contract allows and reads declared binaries back; never a file."""
        spec = self.contract["server_package"]
        package = str(unit.get("package") or "")
        if not re.fullmatch(str(spec["package_pattern"]), package):
            raise RefusalError(
                "package-not-allowed",
                f"{request.unit} names package {package!r}; the contract allows {spec['package_pattern']}",
            )
        binaries = [str(b) for b in unit.get("binaries") or []]
        outside = [b for b in binaries if b not in spec["binaries_allowed"]]
        if not binaries or outside:
            raise RefusalError(
                "binaries-not-allowed",
                f"{request.unit} binaries {binaries} must be a non-empty subset of {spec['binaries_allowed']}",
            )
        if unit.get("files"):
            raise RefusalError(
                "files-not-allowed",
                f"{request.unit} is a package unit and declares files",
            )
        plan.package = package
        plan.binaries = binaries

    def read_binary(self, name: str) -> ModelBinaryReading:
        found = self.run(["sh", "-c", 'command -v "$1"', "sh", name])
        path = found.stdout.strip() if found.returncode == 0 else ""
        on_path = bool(path)
        if not path:
            root = str(self.fs_root).rstrip("/")
            for pattern in self.contract["server_package"]["binary_dirs"]:
                hits = sorted(
                    glob.glob(f"{root}{pattern}/{name}"),
                    reverse=True,
                )
                hits = [h for h in hits if os.access(h, os.X_OK)]
                if hits:
                    path = hits[0][len(root) :] if root else hits[0]
                    break
        return ModelBinaryReading(
            name=name, present=bool(path), path=path, on_path=on_path
        )

    def read_capability(
        self, request: ModelNetUnitsRequest, plan: UnitPlan
    ) -> ModelHostCapabilityReadback:
        readings = [self.read_binary(name) for name in plan.binaries]
        missing = [r.name for r in readings if not r.present]
        return ModelHostCapabilityReadback(
            host_name=request.host_name,
            package=plan.package,
            binaries=readings,
            missing=missing,
            present=not missing,
        )

    def package_unit(
        self, request: ModelNetUnitsRequest, plan: UnitPlan
    ) -> ModelNetUnitsResult:
        if request.mode == "uninstall":
            raise RefusalError(
                "uninstall-not-supported",
                f"{plan.name} is a package unit; this node never removes a server package",
            )
        spec = self.contract["server_package"]
        command_dir = str(spec["command_dir"])
        record = self.read_capability(request, plan)
        out, changed = "", False
        if request.mode == "install" and record.missing:
            manager = str(spec["package_manager"])
            self.write_cluster_dropin()
            done = self.run([*self.sudo, manager, "install", "-y", plan.package])
            out += f"installed package {plan.package}\n"
            changed = True
            if done.returncode != 0:
                return self.result(
                    request,
                    1,
                    out=out,
                    error=f"{manager} install {plan.package} failed: {done.stderr.strip()}\n",
                    plan=plan,
                    changed=True,
                    capability=record,
                )
            record = self.read_capability(request, plan)
        off_path = [r for r in record.binaries if r.present and not r.on_path]
        if request.mode == "install" and off_path:
            for reading in off_path:
                link = f"{command_dir}/{reading.name}"
                done = self.run([*self.sudo, "ln", "-sfn", reading.path, link])
                if done.returncode != 0:
                    return self.result(
                        request,
                        1,
                        out=out,
                        error=f"ln {link} failed: {done.stderr.strip()}\n",
                        plan=plan,
                        changed=changed,
                        capability=record,
                    )
                out += f"linked {link} -> {reading.path}\n"
                changed = True
            record = self.read_capability(request, plan)
        elif request.mode == "dry-run":
            if record.missing:
                out += f"would install package {plan.package}\n"
            for reading in off_path:
                out += f"would link {reading.name} into {command_dir}\n"
            changed = bool(record.missing or off_path)
        for reading in record.binaries:
            if not reading.present:
                out += f"{reading.name} MISSING\n"
                continue
            note = "" if reading.on_path else " (not on PATH)"
            out += f"{reading.name} present {reading.path}{note}\n"
        met = all(r.on_path for r in record.binaries)
        if met and not changed:
            out = f"no change: {plan.name} already matches its declaration\n" + out
        code = 0 if met or request.mode == "dry-run" else 1
        return self.result(
            request, code, out=out, plan=plan, changed=changed, capability=record
        )

    def write_cluster_dropin(self) -> None:
        """Stop the server package from creating (and starting) a default database cluster when it installs."""
        spec = self.contract["server_package"]
        path = self.fs_root / str(spec["cluster_dropin"]).lstrip("/")
        if self.sudo:
            done = self.run(
                [*self.sudo, "install", "-d", "-m", "0755", str(path.parent)]
            )
            if done.returncode:
                raise OSError(
                    f"install -d {path.parent} failed ({done.returncode}): {done.stderr.strip()}"
                )
        self.write(path, str(spec["cluster_dropin_content"]).encode(), 0o644)

    def check_slice(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, spec: dict[str, Any]
    ) -> None:
        """A slice unit installs the slice it names: the declared slice is the basename of exactly one destination."""
        suffix = str(spec.get("destination_suffix") or "")
        basenames = [item.destination.rsplit("/", 1)[-1] for item in plan.files]
        named = basenames.count(plan.slice)
        if (suffix and not plan.slice.endswith(suffix)) or named != 1:
            raise RefusalError(
                "slice-file-mismatch",
                f"{request.unit} declares slice {plan.slice!r}, which is not the basename"
                f" of exactly one of {basenames}",
            )

    def file_plan(
        self,
        request: ModelNetUnitsRequest,
        entry: dict[str, Any],
        spec: dict[str, Any],
        plan: UnitPlan,
    ) -> FilePlan:
        destination = str(entry["destination"])
        roots = [str(r) for r in spec["destination_roots"]]
        suffix = str(spec.get("destination_suffix") or "")
        clean = os.path.normpath(destination) == destination
        dropin = self.is_dropin_destination(destination, spec, plan)
        if not dropin and (
            not clean
            or not any(destination.startswith(r) for r in roots)
            or "/" in destination[len(max(roots, key=destination.startswith)) :]
            or (suffix and not destination.endswith(suffix))
        ):
            raise RefusalError(
                "destination-not-allowed",
                f"{destination} is not a file directly under {roots} for kind {plan.kind}",
            )
        path = self.fs_root / destination.lstrip("/")
        mode = int(str(entry["mode"]), 8)
        item = FilePlan(destination=destination, path=path, mode=mode)
        item.is_unit_file = destination.startswith("/etc/systemd/system/")
        item.group = str(spec.get("group") or self.contract["default_file_group"])
        item.secret = bool(entry.get("secrets"))
        item.is_dropin = dropin
        if request.mode != "uninstall":
            item.data = self.payload(request, entry, plan, item)
        try:
            item.installed = self.read_installed(path)
            item.installed_mode = path.stat().st_mode & 0o777
        except FileNotFoundError:
            pass
        return item

    def read_installed(self, path: Path) -> bytes:
        """The bytes installed at ``path``; a file the caller may not read (a root:nut 0640 config) is read through sudo."""
        try:
            return path.read_bytes()
        except PermissionError:
            if not self.sudo:
                raise
        done = self.run([*self.sudo, "cat", str(path)])
        if done.returncode:
            raise OSError(
                f"cat {path} failed ({done.returncode}): {done.stderr.strip()}"
            )
        return done.stdout.encode("utf-8")

    def payload(
        self,
        request: ModelNetUnitsRequest,
        entry: dict[str, Any],
        plan: UnitPlan,
        item: FilePlan,
    ) -> bytes:
        source = str(entry.get("source") or "")
        content = str(entry.get("content") or "")
        if source and content:
            raise RefusalError(
                "payload-source-ambiguous",
                f"{item.destination} declares both source and content",
            )
        if not source and not content:
            raise RefusalError(
                "payload-source-missing",
                f"{item.destination} declares neither source nor content",
            )
        if content:
            source = "inline content"
            data = content.encode("utf-8")
        else:
            if "/" in source or source in ("", ".", ".."):
                raise RefusalError(
                    "source-not-allowed",
                    f"payload {source!r} is not a plain file name",
                )
            try:
                data = (Path(request.overlay_root) / source).read_bytes()
            except OSError as exc:
                raise RefusalError("payload-unreadable", f"{source}: {exc}") from exc
        if entry.get("encoding"):
            if entry["encoding"] != "base64":
                raise RefusalError(
                    "encoding-not-supported",
                    f"{source} declares encoding {entry['encoding']!r}",
                )
            try:
                data = base64.b64decode(data, validate=False)
            except (binascii.Error, ValueError) as exc:
                raise RefusalError("payload-undecodable", f"{source}: {exc}") from exc
        template = data
        limits_rule = self.contract["power_limits"]
        limited = item.destination == limits_rule["destination"]
        render = entry.get("render")
        if limited and render != "values":
            raise RefusalError(
                "power-limit-not-templated",
                f"{item.destination} holds power limits and must be a `render: values` template",
            )
        if render:
            rule = (self.contract.get("render") or {}).get(str(render))
            if rule is None:
                raise RefusalError(
                    "render-not-supported", f"{source} asks for render {render!r}"
                )
            if str(render) == "values":
                data = self.render_values(
                    source,
                    entry,
                    plan,
                    item,
                    data,
                    rule,
                    later=self.limit_placeholders(entry) if limited else frozenset(),
                )
            else:
                placeholder = str(rule["placeholder"]).encode()
                if placeholder not in data:
                    raise RefusalError(
                        "template-lacks-placeholder",
                        f"{source} has no {rule['placeholder']}",
                    )
                if not plan.interface:
                    plan.interface = self.host_interface()
                data = data.replace(placeholder, plan.interface.encode())
                plan.rendered = data.decode("utf-8")
                item.rendered = True
        if plan.serving and item.is_unit_file and not item.is_dropin:
            self.check_serving_restart(item.destination, data)
        pin = entry.get("sha256") or (entry.get("sha256_by_host") or {}).get(
            request.host_name
        )
        if pin:
            item.pinned = True
            if hashlib.sha256(data).hexdigest() != str(pin):
                raise RefusalError(
                    "digest-mismatch",
                    f"{item.destination}: rendered bytes hash to {hashlib.sha256(data).hexdigest()}, the declared pin is {pin}",
                )
        if item.destination == self.contract["nut_low_battery"]["destination"]:
            data = self.add_low_battery_limits(request, item, data)
        if limited:
            data = self.fill_power_limits(request, source, entry, plan, item, template)
        if entry.get("secrets"):
            data = self.fill_secrets(entry, data)
        return data

    def limit_placeholders(self, entry: dict[str, Any]) -> frozenset[str]:
        """The limit placeholders of the cards the entry names; the settings store fills them."""
        rule = self.contract["power_limits"]
        values = entry.get("values")
        if not isinstance(values, dict):
            return frozenset()
        prefix = str(rule["name_prefix"])
        return frozenset(
            f"__{rule['watts_prefix']}{str(name).removeprefix(prefix)}__"
            for name in values
            if str(name).startswith(prefix)
        )

    def fill_power_limits(
        self,
        request: ModelNetUnitsRequest,
        source: str,
        entry: dict[str, Any],
        plan: UnitPlan,
        item: FilePlan,
        template: bytes,
    ) -> bytes:
        """Render the pinned template again with this host's limits from the settings store."""
        rule = self.contract["power_limits"]
        values = dict(entry.get("values") or {})
        prefix = str(rule["name_prefix"])
        cards = {
            str(name).removeprefix(prefix): str(value)
            for name, value in values.items()
            if str(name).startswith(prefix)
        }
        if not cards:
            raise RefusalError(
                "power-limit-not-templated",
                f"{item.destination} names no card by a {prefix} value",
            )
        try:
            overlay = self.power_limits_reader()
        except NodeOverlayError as exc:
            raise RefusalError("power-limits-unread", str(exc)) from None
        except (
            Exception
        ) as exc:  # any other failure is the same fact: no limit was read
            raise RefusalError(
                "power-limits-unread",
                f"settings overlay {POWER_LIMITS_OVERLAY_ID} could not be read ({type(exc).__name__})",
            ) from None
        host = next((h for h in overlay.hosts if h.name == request.host_name), None)
        stored = {card.name: card.watts for card in host.cards} if host else {}
        for index, card in cards.items():
            if card not in stored:
                raise RefusalError(
                    "power-limit-unset",
                    f"settings overlay {POWER_LIMITS_OVERLAY_ID} key hosts holds no limit for {card!r}"
                    f" of {request.host_name!r}",
                )
            values[f"{rule['watts_prefix']}{index}"] = stored[card]
        return self.render_values(
            source,
            {**entry, "values": values},
            plan,
            item,
            template,
            self.contract["render"]["values"],
        )

    def add_low_battery_limits(
        self, request: ModelNetUnitsRequest, item: FilePlan, data: bytes
    ) -> bytes:
        """End the file's one UPS section with this host's limits from the settings store."""
        rule = self.contract["nut_low_battery"]
        text = data.decode("utf-8")
        sections = [line for line in text.splitlines() if line.lstrip().startswith("[")]
        if len(sections) != 1:
            raise RefusalError(
                "ups-section-ambiguous",
                f"{item.destination} holds {len(sections)} UPS sections; the limits belong to exactly one",
            )
        try:
            overlay = self.low_battery_reader()
        except NodeOverlayError as exc:
            raise RefusalError("low-battery-limits-unread", str(exc)) from None
        except (
            Exception
        ) as exc:  # any other failure is the same fact: no limit was read
            raise RefusalError(
                "low-battery-limits-unread",
                f"settings overlay {LOW_BATTERY_OVERLAY_ID} could not be read ({type(exc).__name__})",
            ) from None
        limits = next((h for h in overlay.hosts if h.name == request.host_name), None)
        if limits is None:
            raise RefusalError(
                "low-battery-limits-unset",
                f"settings overlay {LOW_BATTERY_OVERLAY_ID} key hosts names no {request.host_name!r}",
            )
        added = "".join(
            f"{str(line).format(**limits.model_dump())}\n" for line in rule["lines"]
        )
        return f"{text.rstrip()}\n{added}".encode()

    def render_values(
        self,
        source: str,
        entry: dict[str, Any],
        plan: UnitPlan,
        item: FilePlan,
        data: bytes,
        rule: dict[str, Any],
        later: frozenset[str] = frozenset(),
    ) -> bytes:
        """Fill the declared values; a placeholder named in ``later`` may be left for the settings store."""
        values = entry.get("values") or {}
        if not isinstance(values, dict):
            raise RefusalError(
                "values-not-mapping", f"{source} declares values that are not a mapping"
            )
        pattern = re.compile(str(rule["placeholder_pattern"]))
        secret_pattern = re.compile(
            str(self.contract["render"]["secret"]["placeholder_pattern"])
        )
        gpu_placeholder = str(rule["gpu_budget_placeholder"])
        found = set(pattern.findall(data.decode("utf-8")))
        declared = {f"__{name}__" for name in values}
        missing = (
            found
            - declared
            - {gpu_placeholder}
            - later
            - set(secret_pattern.findall(data.decode("utf-8")))
        )
        if missing:
            raise RefusalError(
                "placeholder-without-value",
                f"{source} has placeholders without values: {sorted(missing)}",
            )
        unused = declared - found
        if unused:
            raise RefusalError(
                "value-without-placeholder",
                f"{source} has values without placeholders: {sorted(unused)}",
            )
        text = data.decode("utf-8")
        if gpu_placeholder in found:
            if plan.gpu_budget is None:
                raise RefusalError(
                    "gpu-budget-not-declared",
                    f"{source} uses {gpu_placeholder} but the unit declares no gpu_budget",
                )
            fraction = self.gpu_fraction(plan.gpu_budget)
            plan.gpu_fraction = fraction
            text = text.replace(gpu_placeholder, fraction)
        for name, value in values.items():
            text = text.replace(f"__{name}__", str(value))
        remaining = (
            set(pattern.findall(text)) - set(secret_pattern.findall(text)) - later
        )
        if remaining:
            raise RefusalError(
                "placeholder-remaining",
                f"{source} still has placeholders after rendering: {sorted(remaining)}",
            )
        plan.rendered = text
        item.rendered = True
        return text.encode("utf-8")

    def fill_secrets(self, entry: dict[str, Any], data: bytes) -> bytes:
        """Fill every declared ``__SECRET_<NAME>__`` placeholder from the secret store.

        The value goes into the bytes alone: it is never printed, never hashed into a result field, and a failure
        names only the folder, the key and the store's outcome.
        """
        secrets = entry.get("secrets") or {}
        rule = self.contract["render"]["secret"]
        placeholder_pattern = re.compile(str(rule["placeholder_pattern"]))
        value_pattern = re.compile(str(rule["value_pattern"]))
        text = data.decode("utf-8")
        for name in secrets:
            if f"__SECRET_{name}__" not in text:
                raise RefusalError("secret-without-placeholder", str(name))
        declared = {f"__SECRET_{name}__" for name in secrets}
        for placeholder in sorted(set(placeholder_pattern.findall(text))):
            if placeholder not in declared:
                raise RefusalError("secret-placeholder-undeclared", placeholder)
        reader = self.secret_reader or functools.partial(
            resolve_secret, store_overlay=self.secret_store
        )
        for name, ref in secrets.items():
            folder = str(ref["folder"])
            key = str(ref["key"])
            try:
                value = reader(folder, key)
            except SecretUnavailableError as unavailable:
                raise RefusalError(
                    "secret-unresolved", f"{folder}/{key}: {unavailable.outcome}"
                ) from None
            if not value or not value_pattern.fullmatch(value):
                raise RefusalError("secret-unsafe-value", f"{folder}/{key}")
            text = text.replace(f"__SECRET_{name}__", value)
        return text.encode("utf-8")

    def is_dropin_destination(
        self, destination: str, spec: dict[str, Any], plan: UnitPlan
    ) -> bool:
        """True for a file in this unit's own ``<service><dir_suffix>`` drop-in directory, as the kind's contract declares it."""
        if os.path.normpath(destination) != destination:
            return False
        dropin_roots = [str(r) for r in spec.get("dropin_roots") or []]
        if not dropin_roots or not plan.service:
            return False
        dir_suffix = str(spec.get("dropin_dir_suffix") or "")
        file_suffix = str(spec.get("dropin_suffix") or "")
        if not dir_suffix or not file_suffix:
            return False
        for root in dropin_roots:
            expected_dir = f"{root}{plan.service}{dir_suffix}"
            if not destination.startswith(expected_dir + "/"):
                continue
            name = destination[len(expected_dir) + 1 :]
            if not name or "/" in name or name == file_suffix:
                continue
            if not name.endswith(file_suffix):
                continue
            return True
        return False

    def check_serving_restart(self, destination: str, data: bytes) -> None:
        policies = [str(p) for p in self.contract["serving_unit"]["restart_policies"]]
        lines = data.decode("utf-8").splitlines()
        restart_lines = [line for line in lines if line.startswith("Restart=")]
        if not restart_lines:
            raise RefusalError(
                "serving-restart-policy",
                f"{destination} is a serving unit file with no Restart= line; allowed policies: {policies}",
            )
        for line in restart_lines:
            value = line.split("=", 1)[1].strip()
            if value not in policies:
                raise RefusalError(
                    "serving-restart-policy",
                    f"{destination} has Restart={value} which is not in {policies}; found line: {line}",
                )

    def gpu_fraction(self, budget: dict[str, Any]) -> str:
        try:
            model = ModelGpuBudget(**budget)
        except (TypeError, ValidationError) as exc:
            raise RefusalError(
                "gpu-budget-incomplete", f"gpu_budget is incomplete or invalid: {exc}"
            ) from exc
        decimals = int(self.contract["serving_unit"]["gpu_fraction_decimals"])
        overhead = (
            model.engine_resident_gib - model.engine_fraction_measured * model.total_gib
        )
        ceiling = (
            model.total_gib - model.co_resident_gib - overhead - model.margin_gib
        ) / model.total_gib
        fraction = math.floor(ceiling * 10**decimals) / 10**decimals
        if fraction <= 0:
            raise RefusalError(
                "gpu-budget-no-room",
                f"the gpu budget leaves no room for the engine (ceiling {ceiling:.4f})",
            )
        kv_tokens = (
            model.kv_cache_tokens_measured
            - (model.engine_fraction_measured - fraction)
            * model.total_gib
            * 2**30
            / model.kv_bytes_per_token
        )
        if kv_tokens < model.max_model_len:
            raise RefusalError(
                "gpu-budget-kv-floor",
                f"kv cache holds {kv_tokens:.0f} tokens but max_model_len is {model.max_model_len}",
            )
        return f"{fraction:.{decimals}f}"

    def host_interface(self) -> str:
        """The interface that carries the lowest-metric IPv4 default route, which must carry an IPv4 address."""
        routes = self.run(["ip", "-4", "route", "show", "default"])
        found: list[tuple[int, str]] = []
        for line in routes.stdout.splitlines():
            words = line.split()
            if not words or words[0] != "default" or "dev" not in words:
                continue
            metric = int(words[words.index("metric") + 1]) if "metric" in words else 0
            found.append((metric, words[words.index("dev") + 1]))
        if not found:
            raise RefusalError(
                "no-default-route",
                "the host has no IPv4 default route to read an interface from",
            )
        name = min(found, key=lambda pair: pair[0])[1]
        if not INTERFACE_NAME.match(name):
            raise RefusalError(
                "interface-name-invalid", f"default route names interface {name!r}"
            )
        addresses = self.run(["ip", "-4", "-o", "addr", "show", "dev", name])
        if " inet " not in addresses.stdout:
            raise RefusalError(
                "interface-has-no-ipv4",
                f"the default-route interface {name} carries no IPv4 address",
            )
        return name

    # ------------------------------------------------------------------ modes

    def dry_run(
        self, request: ModelNetUnitsRequest, plan: UnitPlan
    ) -> ModelNetUnitsResult:
        lines, changed = self.describe(plan)
        wake = self.needs_start(plan)
        if wake:
            lines.append(f"would start {plan.service}")
        changed = changed or wake
        outside = self.outside_slice(plan) if plan.service else None
        if outside:
            lines.append(
                f"would stop, move the left processes and start: {outside.describe()}"
            )
            changed = True
        if not changed:
            lines.append(f"no change: {plan.name} already matches its declaration")
        return self.result(
            request, 0, out="\n".join(lines) + "\n", plan=plan, changed=changed
        )

    def describe(self, plan: UnitPlan) -> tuple[list[str], bool]:
        lines, changed = [], False
        for item in plan.files:
            if item.state == "identical":
                lines.append(f"unchanged {item.destination}")
            else:
                changed = True
                detail = (
                    "content withheld: carries a secret"
                    if item.secret
                    else f"sha256 {item.digest}"
                )
                lines.append(f"would write {item.destination} ({item.state}, {detail})")
        return lines, changed

    def status(
        self, request: ModelNetUnitsRequest, plan: UnitPlan
    ) -> ModelNetUnitsResult:
        out, failed = "", 0
        for item in plan.files:
            label = {
                "identical": "identical",
                "absent": "absent",
                "differs": "differs",
                "mode": "mode differs",
            }[item.state]
            out += f"{label} {item.destination}\n"
            failed |= item.state != "identical"
        if plan.slice:
            readings = self.slice_properties(
                plan.slice, [str(p) for p in self.contract["slice"]["read_properties"]]
            )
            out += "".join(f"{name}={value}\n" for name, value in readings.items())
            defect = self.slice_defect(readings)
            if defect:
                out += f"{plan.slice} {defect[0]} is not limited as declared\n"
                failed = True
        elif plan.service or plan.restart:
            service = plan.service or plan.restart
            active = self.is_active(service)
            out += f"{service} {'active' if active else 'NOT RUNNING: inactive'}\n"
            failed |= not active
            outside = self.outside_slice(plan) if plan.service else None
            if outside:
                out += f"{outside.describe()}\n"
                failed = True
        else:
            check = self.run([*self.sudo, str(self.contract["sshd"]["binary"]), "-t"])
            out += (
                "sshd -t ok\n"
                if check.returncode == 0
                else f"sshd -t failed: {check.stderr.strip()}\n"
            )
            failed |= check.returncode != 0
        for service in plan.active_services:
            active = self.is_active(str(service))
            out += f"{service} {'active' if active else 'NOT RUNNING: inactive'}\n"
            failed |= not active
        return self.result(request, int(bool(failed)), out=out, plan=plan)

    def install(
        self, request: ModelNetUnitsRequest, plan: UnitPlan
    ) -> ModelNetUnitsResult:
        todo = [item for item in plan.files if item.state != "identical"]
        if plan.slice:
            return self.install_slice(request, plan, todo)
        if plan.keeps_running:
            return self.install_keeping_running(request, plan, todo)
        if plan.service:
            return self.install_service(request, plan, todo)
        if plan.restart:
            return self.install_restarted(request, plan, todo)
        return self.install_dropins(request, plan, todo)

    def install_keeping_running(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, todo: list[FilePlan]
    ) -> ModelNetUnitsResult:
        """Write a packaged service's drop-ins and start it when it is enabled and down; never restart or stop it."""
        out = ""
        for item in todo:
            self.write(item.path, item.data, item.mode, item.group)
            out += f"wrote {item.destination} (sha256 {item.digest})\n"
        if todo:
            self.systemctl("daemon-reload")
        if self.enabled_and_down(plan.service):
            self.systemctl("start", plan.service)
            out += f"started {plan.service}\n"
            if not self.is_active(plan.service):
                return self.result(
                    request,
                    1,
                    out=out,
                    error=f"{plan.service} is not active after the start\n",
                    plan=plan,
                    changed=True,
                )
        if not out:
            out = f"no change: {plan.name} already matches its declaration\n"
            return self.result(request, 0, out=out, plan=plan)
        return self.result(request, 0, out=out, plan=plan, changed=True)

    def enabled_and_down(self, service: str) -> bool:
        """A loaded, enabled service that is not running; a disabled or absent one is left as it is."""
        read = self.slice_properties(
            service, ["LoadState", "UnitFileState", "ActiveState"]
        )
        return (
            read.get("LoadState") == "loaded"
            and read.get("UnitFileState") == "enabled"
            and read.get("ActiveState") in ("inactive", "failed")
        )

    def install_service(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, todo: list[FilePlan]
    ) -> ModelNetUnitsResult:
        out = ""
        if not todo and self.is_active(plan.service) and not self.outside_slice(plan):
            return self.result(
                request,
                0,
                out=f"no change: {plan.name} already matches its declaration\n",
                plan=plan,
            )
        for item in todo:
            self.write(item.path, item.data, item.mode, item.group)
            out += (
                f"wrote {item.destination} (carries a secret; digest withheld)\n"
                if item.secret
                else f"wrote {item.destination} (sha256 {item.digest})\n"
            )
        if any(item.is_unit_file for item in todo):
            self.systemctl("daemon-reload")
        self.systemctl("enable", plan.service)
        outside = self.outside_slice(plan)
        if outside:
            out += self.move_into_slice(outside)
        else:
            self.systemctl("restart" if todo else "start", plan.service)
            out += f"{'restarted' if todo else 'started'} {plan.service}\n"
        if not self.is_active(plan.service):
            return self.result(
                request,
                1,
                out=out,
                error=f"{plan.service} is not active after the install\n",
                plan=plan,
                changed=True,
            )
        still = self.outside_slice(plan) if outside else None
        if still:
            return self.result(
                request,
                1,
                reason="slice-not-applied",
                out=out,
                error=f"{still.describe()}\n",
                plan=plan,
                changed=True,
            )
        for service in plan.active_services:
            if not self.is_active(str(service)):
                return self.result(
                    request,
                    1,
                    out=out,
                    error=f"{service} is not active after the install\n",
                    plan=plan,
                    changed=True,
                )
        return self.result(
            request, 0, out=out + f"{plan.service} active\n", plan=plan, changed=True
        )

    def outside_slice(self, plan: UnitPlan) -> OutsideSlice | None:
        """Where the plan's service holds processes, when that is not under the slice systemd reads for it.

        Only a unit whose declared files name a ``Slice=`` is read; any other is left to a plain restart.
        """
        if not any(
            line.startswith(b"Slice=")
            for item in plan.files
            for line in item.data.splitlines()
        ):
            return None
        service = plan.service
        readings = self.slice_properties(service, ["Slice", "ControlGroup"])
        slice_name = readings.get("Slice", "")
        cgroup = readings.get("ControlGroup", "")
        if not slice_name or not cgroup.startswith("/"):
            return None
        parent = cgroup.rsplit("/", 2)[-2] or str(
            self.contract["slice_move"]["root_slice"]
        )
        if parent == slice_name:
            return None
        return OutsideSlice(service, slice_name, cgroup, parent)

    def move_into_slice(self, outside: OutsideSlice) -> str:
        """Stop the service, empty its old cgroup and start it, so that it starts in its declared slice."""
        self.systemctl("stop", outside.service)
        try:
            moved = self.empty_cgroup(outside)
        finally:
            self.systemctl("start", outside.service)
        return (
            f"stopped {outside.service}; moved {moved} processes out of {outside.cgroup}; "
            f"started {outside.service}\n"
        )

    def cgroup_processes(self, cgroup: str) -> list[int]:
        root = self.fs_root / "sys/fs/cgroup" / cgroup.lstrip("/")
        pids: list[int] = []
        for listing in sorted(root.rglob("cgroup.procs")):
            pids += [int(pid) for pid in listing.read_text(encoding="utf-8").split()]
        return pids

    def empty_cgroup(self, outside: OutsideSlice) -> int:
        """Move what the stopped service left into a scope beside it; returns how many processes were moved.

        The scope goes in the slice the processes are already in: the start of the new slice is held while the
        service's own jobs run. ``DefaultDependencies=false`` keeps a shutdown treating them as it did inside the unit.
        """
        rule = self.contract["slice_move"]
        pause = float(rule["read_interval_seconds"])
        stem = outside.service.rsplit(".", 1)[0]
        moved: set[int] = set()
        for _ in range(int(rule["attempts"])):
            pids = self.cgroup_processes(outside.cgroup)
            if not pids:
                break
            scope = f"{stem}-left-{uuid.uuid4().hex[:12]}.scope"
            call = [*self.sudo, "busctl", "call", *(str(a) for a in rule["manager"])]
            call += ["StartTransientUnit", "ssa(sv)a(sa(sv))", scope, "fail", "3"]
            call += ["PIDs", "au", str(len(pids)), *(str(pid) for pid in pids)]
            call += ["Slice", "s", outside.parent]
            call += ["DefaultDependencies", "b", "false", "0"]
            if self.run(call).returncode:
                # a process that exited between the read and the call fails the whole call: read again
                self.sleep(pause)
                continue
            moved.update(pids)
            for _ in range(int(rule["reads_per_attempt"])):
                if not self.cgroup_processes(outside.cgroup):
                    break
                self.sleep(pause)
        return len(moved)

    def install_restarted(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, todo: list[FilePlan]
    ) -> ModelNetUnitsResult:
        """Write the declared files and restart the kind's service; never enable, disable or stop it."""
        if not todo:
            return self.result(
                request,
                0,
                out=f"no change: {plan.name} already matches its declaration\n",
                plan=plan,
            )
        out = ""
        for item in todo:
            self.write(item.path, item.data, item.mode, item.group)
            out += f"wrote {item.destination} (sha256 {item.digest})\n"
        self.systemctl("restart", plan.restart)
        out += f"restarted {plan.restart}\n"
        if not self.is_active(plan.restart):
            return self.result(
                request,
                1,
                out=out,
                error=f"{plan.restart} is not active after the install\n",
                plan=plan,
                changed=True,
            )
        return self.result(
            request, 0, out=out + f"{plan.restart} active\n", plan=plan, changed=True
        )

    def install_dropins(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, todo: list[FilePlan]
    ) -> ModelNetUnitsResult:
        if not todo:
            return self.result(
                request,
                0,
                out=f"no change: {plan.name} already matches its declaration\n",
                plan=plan,
            )
        out = ""
        for item in todo:
            self.write(item.path, item.data, item.mode, item.group)
            out += (
                f"wrote {item.destination} (carries a secret; digest withheld)\n"
                if item.secret
                else f"wrote {item.destination} (sha256 {item.digest})\n"
            )
        failure = self.validate_sshd(plan, todo)
        if failure:
            return self.result(request, 1, out=out, error=failure, plan=plan)
        return self.reload_sshd(request, plan, out)

    def install_slice(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, todo: list[FilePlan]
    ) -> ModelNetUnitsResult:
        spec = self.contract["slice"]
        properties = [str(p) for p in spec["read_properties"]]
        if not todo and not self.slice_defect(
            self.slice_properties(plan.slice, properties)
        ):
            return self.result(
                request,
                0,
                out=f"no change: {plan.name} already matches its declaration\n",
                plan=plan,
            )
        out = ""
        for item in todo:
            self.write(item.path, item.data, item.mode)
            out += f"wrote {item.destination} (sha256 {item.digest})\n"
        if any(item.is_unit_file for item in todo):
            self.systemctl("daemon-reload")
        self.systemctl("start", plan.slice)
        out += f"started {plan.slice}\n"
        readings = self.slice_properties(plan.slice, properties)
        out += "".join(f"{name}={value}\n" for name, value in readings.items())
        defect = self.slice_defect(readings)
        if defect:
            return self.result(
                request,
                1,
                reason="slice-limit-unapplied",
                out=out,
                error=f"{plan.slice} reads {defect[1]}; the slice is not limited as declared\n",
                plan=plan,
                changed=True,
            )
        return self.result(request, 0, out=out, plan=plan, changed=True)

    def uninstall(
        self, request: ModelNetUnitsRequest, plan: UnitPlan
    ) -> ModelNetUnitsResult:
        present = [item for item in plan.files if item.installed is not None]
        out = ""
        if plan.slice:
            # The rollback: stopping the slice and removing its file returns the pool to the host default.
            if present:
                self.systemctl("stop", plan.slice)
                for item in present:
                    self.remove(item.path)
                    out += f"removed {item.destination}\n"
                self.systemctl("daemon-reload")
        elif plan.restart:
            for item in present:
                self.remove(item.path)
                out += f"removed {item.destination}\n"
            if present:
                self.systemctl("restart", plan.restart)
                out += f"restarted {plan.restart}\n"
        elif plan.keeps_running:
            for item in present:
                self.remove(item.path)
                out += f"removed {item.destination}\n"
            if present:
                self.systemctl("daemon-reload")
        elif plan.service:
            if present:
                self.systemctl("disable", "--now", plan.service)
            for item in present:
                self.remove(item.path)
                out += f"removed {item.destination}\n"
            if any(item.is_unit_file for item in present):
                self.systemctl("daemon-reload")
        else:
            if not present:
                return self.result(
                    request,
                    0,
                    out=f"no change: {plan.name} has no installed file\n",
                    plan=plan,
                )
            for item in present:
                self.remove(item.path)
                out += f"removed {item.destination}\n"
            failure = self.validate_sshd(plan, present)
            if failure:
                return self.result(request, 1, out=out, error=failure, plan=plan)
            return self.reload_sshd(request, plan, out)
        if not present:
            out = f"no change: {plan.name} has no installed file\n"
        return self.result(request, 0, out=out, plan=plan, changed=bool(present))

    # ------------------------------------------------------------------ sshd

    def validate_sshd(self, plan: UnitPlan, touched: list[FilePlan]) -> str:
        """Run ``sshd -t``; on a failure put every touched file back as it was and say nothing was reloaded."""
        check = self.run([*self.sudo, str(self.contract["sshd"]["binary"]), "-t"])
        if check.returncode == 0:
            return ""
        for item in touched:
            if item.installed is None:
                self.remove(item.path)
            else:
                self.write(
                    item.path,
                    item.installed,
                    item.installed_mode or item.mode,
                    item.group,
                )
        names = ", ".join(item.destination for item in touched)
        return (
            f"sshd -t failed (exit {check.returncode}): {(check.stderr or check.stdout).strip()}\n"
            f"restored {names} to what it was; sshd was not reloaded\n"
        )

    def reload_sshd(
        self, request: ModelNetUnitsRequest, plan: UnitPlan, out: str
    ) -> ModelNetUnitsResult:
        service = next(
            (s for s in self.contract["sshd"]["services"] if self.is_active(str(s))), ""
        )
        if not service:
            return self.result(
                request,
                1,
                out=out,
                error=f"sshd -t passed but none of {self.contract['sshd']['services']} is active to reload\n",
                plan=plan,
                changed=True,
            )
        reloaded = self.systemctl("reload", str(service))
        if reloaded.returncode:
            return self.result(
                request,
                reloaded.returncode,
                out=out,
                error=reloaded.stderr,
                plan=plan,
                changed=True,
            )
        out += f"sshd -t ok; reloaded {service} (sessions already open stay)\n"
        if not self.is_active(str(service)):
            return self.result(
                request,
                1,
                out=out,
                error=f"{service} is not active after the reload\n",
                plan=plan,
                changed=True,
            )
        return self.result(request, 0, out=out, plan=plan, changed=True)

    # ------------------------------------------------------------------ host side

    def systemctl(self, *args: str) -> subprocess.CompletedProcess[str]:
        done = self.run([*self.sudo, "systemctl", *args])
        if (
            done.returncode == COMMAND_NOT_FINISHED
            and args[0] in ("start", "restart")
            and self.start_finished(args[1])
        ):
            return subprocess.CompletedProcess(done.args, 0, done.stdout, "")
        if done.returncode and args[0] in (
            "daemon-reload",
            "enable",
            "start",
            "restart",
        ):
            raise OSError(
                f"systemctl {' '.join(args)} failed ({done.returncode}): {done.stderr.strip()}"
            )
        return done

    def start_finished(self, service: str) -> bool:
        """Whether a start that outlived our own wait ended with the service active.

        systemd goes on with the start and ends it at the unit's own ``TimeoutStartSec``, so that is the limit here too.
        A service that failed and waits for its automatic restart also reads ``activating``; it has not started.
        """
        while True:
            read = self.slice_properties(service, ["ActiveState", "SubState"])
            state = read.get("ActiveState", "")
            if (
                state not in ("activating", "deactivating")
                or read.get("SubState") == "auto-restart"
            ):
                return state == "active"
            self.sleep(float(self.contract["service_start"]["read_interval_seconds"]))

    def is_active(self, service: str) -> bool:
        done = self.run(["systemctl", "is-active", service])
        return done.returncode == 0 and done.stdout.strip() == "active"

    def slice_properties(self, unit: str, properties: list[str]) -> dict[str, str]:
        """``systemctl show <unit> -p <P> ...`` through the injected runner; every ``Name=value`` line it printed."""
        argv = ["systemctl", "show", unit]
        for name in properties:
            argv += ["-p", name]
        done = self.run(argv)
        if done.returncode:
            raise OSError(
                f"systemctl show {unit} failed ({done.returncode}): {done.stderr.strip()}"
            )
        readings: dict[str, str] = {}
        for line in done.stdout.splitlines():
            name, _, value = line.partition("=")
            if name:
                readings[name] = value.strip()
        return readings

    def slice_defect(self, readings: dict[str, str]) -> tuple[str, str] | None:
        """The first declared limit the running slice does not hold, as ``(name, Name=value)``; None when all hold."""
        spec = self.contract["slice"]
        unbounded = str(spec["unbounded_value"])
        for name in [str(p) for p in spec["bounded_required"]]:
            if readings.get(name, unbounded) == unbounded:
                return name, f"{name}={readings.get(name, unbounded)}"
        for name in [str(p) for p in spec["zero_required"]]:
            if readings.get(name, "") != "0":
                return name, f"{name}={readings.get(name, '')}"
        return None

    def needs_start(self, plan: UnitPlan) -> bool:
        if not plan.service or any(i.state != "identical" for i in plan.files):
            return False
        if plan.keeps_running:
            return self.enabled_and_down(plan.service)
        return not self.is_active(plan.service)

    def write(self, path: Path, data: bytes, mode: int, group: str = "root") -> None:
        if self.sudo:
            with tempfile.TemporaryDirectory(prefix="net-units-") as scratch:
                staged = Path(scratch) / "payload"
                staged.write_bytes(data)
                done = self.run(
                    [
                        *self.sudo,
                        "install",
                        "-D",  # a unit's drop-in directory may not exist yet
                        "-m",
                        f"{mode:04o}",
                        "-o",
                        "root",
                        "-g",
                        group,
                        str(staged),
                        str(path),
                    ]
                )
            if done.returncode:
                raise OSError(
                    f"install {path} failed ({done.returncode}): {done.stderr.strip()}"
                )
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = path.with_name(path.name + ".new")
        staged.write_bytes(data)
        staged.chmod(mode)
        if os.geteuid() == 0:
            os.chown(staged, 0, grp.getgrnam(group).gr_gid)
        os.replace(staged, path)

    def remove(self, path: Path) -> None:
        if self.sudo:
            done = self.run([*self.sudo, "rm", "-f", str(path)])
            if done.returncode:
                raise OSError(
                    f"rm {path} failed ({done.returncode}): {done.stderr.strip()}"
                )
            return
        path.unlink(missing_ok=True)

    @staticmethod
    def result(
        request: ModelNetUnitsRequest,
        code: int,
        *,
        status: str = "",
        reason: str = "",
        out: str = "",
        error: str = "",
        plan: UnitPlan | None = None,
        changed: bool = False,
        capability: ModelHostCapabilityReadback | None = None,
    ) -> ModelNetUnitsResult:
        return ModelNetUnitsResult(
            unit=request.unit,
            mode=request.mode,
            status=status or ("failure" if code else "success"),
            exit_code=code,
            reason=reason,
            stdout=out,
            stderr=error,
            changed=changed,
            rendered=plan.rendered if plan else "",
            interface=plan.interface if plan else "",
            digests={
                i.destination: i.digest for i in plan.files if i.data and not i.secret
            }
            if plan
            else {},
            gpu_memory_utilization=plan.gpu_fraction if plan else "",
            capability=capability,
        )
