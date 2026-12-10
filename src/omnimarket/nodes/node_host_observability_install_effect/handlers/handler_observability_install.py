# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install, inspect and read back Prometheus, Grafana and the host exporter on declared lab hosts.

The settings (an overlay) declare the targets, the images, the addresses, the ports, the thresholds and the
retention. The ``lab_hosts`` table says which hosts exist. This handler renders the files, writes them on the
observer host and installs each container through the container unit installer node (run as a command, never
imported), so no container is started by hand. ``readback`` asks Prometheus for every ``lab_hosts`` row.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.overlay_keys.model_overlay_documents import ModelLabHostsTable
from omnimarket.nodes.node_event_emit_effect.handlers.handler_event_emit_effect import (
    HandlerEventEmitEffect,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_result import (
    ModelEmitResult,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.render_observability import (
    PROCESS_CPU,
    PROMETHEUS_CONFIG,
    PROMETHEUS_RULES,
    launchd_plist_path,
    lint_launchd_plist,
    render_container_units_overlay,
    render_host_files,
    render_launchd_plist,
    units_for_host,
)
from omnimarket.nodes.node_host_observability_install_effect.models.model_observability import (
    ModelObservabilityInstallRequest,
    ModelObservabilityInstallResult,
    ModelObservabilityOverlay,
)

NODE_NAME = "node_host_observability_install_effect"
OVERLAY_ENV = "ONEX_HOST_OBSERVABILITY_OVERLAY"
CONTAINER_UNITS_MODULE = "omnimarket.nodes.node_host_installer_container_units"
UNITS_OVERLAY_NAME = "container-units.overlay.yaml"
CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
READING_EVENT_TYPE = "lab_host_health.read"

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]
HttpGet = Callable[[str], str]
HostsReader = Callable[[str], ModelLabHostsTable]
Emitter = Callable[[ModelEmitRequest], ModelEmitResult]
Clock = Callable[[], datetime]


def emit_to_bus(request: ModelEmitRequest) -> ModelEmitResult:
    """Hand one event to the event emit node, which spools it durably and publishes it."""
    return HandlerEventEmitEffect().handle(request)


def utc_now() -> datetime:
    return datetime.now(UTC)


def run_command(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    """Run a host command; a missing program reads as exit status 127."""
    try:
        return subprocess.run(
            list(command), capture_output=True, text=True, check=False
        )
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(list(command), 127, "", str(exc))


def http_get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as response:
        return str(response.read().decode("utf-8"))


def read_hosts(hosts_file: str) -> ModelLabHostsTable:
    """The host table: a pinned file when given, else the table the settings overlay declares."""
    if hosts_file:
        document = yaml.safe_load(Path(hosts_file).read_text(encoding="utf-8"))
        return ModelLabHostsTable.model_validate(document)
    return resolve_lab_hosts_table()


class HandlerObservabilityInstall:
    """One request, one result; the runner, the HTTP read, the host table reader and the interpreter are injected."""

    def __init__(
        self,
        *,
        run: Runner = run_command,
        get: HttpGet = http_get,
        hosts: HostsReader = read_hosts,
        python: str = sys.executable,
        environ: Mapping[str, str] | None = None,
        emit: Emitter = emit_to_bus,
        now: Clock = utc_now,
    ) -> None:
        self.emit = emit
        self.now = now
        self.run = run
        self.get = get
        self.hosts = hosts
        self.python = python
        self.environ = os.environ if environ is None else environ

    def handle(
        self, request: ModelObservabilityInstallRequest
    ) -> ModelObservabilityInstallResult:
        try:
            overlay = self._overlay(request.overlay_file)
            table = self.hosts(request.hosts_file)
        except (NodeOverlayError, ValueError, OSError, yaml.YAMLError) as exc:
            return ModelObservabilityInstallResult(
                exit_code=3, stderr=f"INDETERMINATE: {type(exc).__name__}: {exc}\n"
            )
        # A collaborator's machine (a row marked contributor) is never scraped and never counted.
        collaborator = [row.name for row in table.hosts if row.contributor]
        names = [row.name for row in table.hosts if not row.contributor]
        refused = sorted(set(overlay.targets) & set(collaborator))
        if refused:
            return ModelObservabilityInstallResult(
                exit_code=1,
                stderr=f"targets {refused} are a collaborator's machines; nothing done\n",
            )
        unknown = sorted(set(overlay.targets) - set(names))
        if unknown:
            return ModelObservabilityInstallResult(
                exit_code=1,
                stderr=f"targets {unknown} are not rows of the lab_hosts table; nothing done\n",
            )
        uncovered = tuple(name for name in names if name not in overlay.targets)
        if request.mode == "readback":
            return self._readback(
                overlay, names, uncovered, tuple(collaborator), request.emit_to_bus
            )
        units = units_for_host(overlay, request.host_name)
        if not units:
            return ModelObservabilityInstallResult(
                exit_code=1,
                stderr=f"{request.host_name} takes no unit of the observability overlay\n",
                uncovered_hosts=uncovered,
            )
        target = overlay.targets.get(request.host_name)
        if target is not None and target.exporter == "launchd":
            return self._launchd(overlay, request.host_name, request.mode, uncovered)
        if request.mode == "dry_run":
            return self._dry_run(overlay, request.host_name, uncovered)
        if request.mode == "status":
            return self._each_unit(
                overlay, request.host_name, units, "status", uncovered
            )
        return self._install(overlay, request.host_name, units, uncovered)

    def _overlay(self, overlay_file: str) -> ModelObservabilityOverlay:
        if overlay_file:
            document = yaml.safe_load(Path(overlay_file).read_text(encoding="utf-8"))
            return load_structured_overlay(
                NODE_NAME, ModelObservabilityOverlay, explicit=document
            )
        return load_structured_overlay(
            NODE_NAME,
            ModelObservabilityOverlay,
            self.environ,
            file_env=OVERLAY_ENV,
        )

    def _dry_run(
        self, overlay: ModelObservabilityOverlay, host: str, uncovered: tuple[str, ...]
    ) -> ModelObservabilityInstallResult:
        out = ""
        for relative, text in render_host_files(overlay, host).items():
            out += f"--- {overlay.config_root}/{relative}\n{text}"
        out += f"--- {UNITS_OVERLAY_NAME}\n" + yaml.safe_dump(
            render_container_units_overlay(overlay, host), sort_keys=False
        )
        return ModelObservabilityInstallResult(
            exit_code=0, stdout=out, uncovered_hosts=uncovered
        )

    def _launchd(
        self,
        overlay: ModelObservabilityOverlay,
        host: str,
        mode: str,
        uncovered: tuple[str, ...],
    ) -> ModelObservabilityInstallResult:
        """A Mac host: the exporter is a launchd job; the property list is linted before anything is written."""
        mac = overlay.launchd_exporter
        assert (
            mac is not None
        )  # the overlay model refuses a launchd target without the section
        plist = launchd_plist_path(overlay)
        text = render_launchd_plist(overlay, host)
        problems = lint_launchd_plist(text, overlay)
        if mode == "status":
            done = self.run(["launchctl", "print", f"{mac.domain}/{mac.label}"])
            return ModelObservabilityInstallResult(
                exit_code=done.returncode,
                stdout=f"== status {mac.label} exit {done.returncode}\n{done.stdout}",
                stderr=done.stderr,
                uncovered_hosts=uncovered,
            )
        verdict = (
            "LINT OK\n"
            if not problems
            else "".join(f"LINT FAIL {p}\n" for p in problems)
        )
        if mode == "dry_run":
            return ModelObservabilityInstallResult(
                exit_code=1 if problems else 0,
                stdout=f"--- {plist}\n{text}{verdict}",
                uncovered_hosts=uncovered,
            )
        if problems:
            return ModelObservabilityInstallResult(
                exit_code=1,
                stdout=verdict,
                stderr=f"the property list for {mac.label} fails its lint; nothing written\n",
                uncovered_hosts=uncovered,
            )
        try:
            self._mkdir(Path(mac.plist_directory))
            wrote = self._write(Path(plist), text)
        except OSError as exc:
            return ModelObservabilityInstallResult(
                exit_code=1,
                stderr=f"cannot write {plist}: {type(exc).__name__}\n",
                uncovered_hosts=uncovered,
            )
        out = f"{'wrote' if wrote else 'unchanged'} {plist}\n"
        if not wrote:
            return ModelObservabilityInstallResult(
                exit_code=0, stdout=out, uncovered_hosts=uncovered
            )
        # A changed list replaces the running job: take the old one down first (a missing job is no error).
        self.run(["launchctl", "bootout", f"{mac.domain}/{mac.label}"])
        done = self.run(["launchctl", "bootstrap", mac.domain, plist])
        return ModelObservabilityInstallResult(
            exit_code=done.returncode,
            stdout=out
            + f"== bootstrap {mac.label} exit {done.returncode}\n{done.stdout}",
            stderr=done.stderr,
            uncovered_hosts=uncovered,
        )

    def _install(
        self,
        overlay: ModelObservabilityOverlay,
        host: str,
        units: list[str],
        uncovered: tuple[str, ...],
    ) -> ModelObservabilityInstallResult:
        root = Path(overlay.config_root)
        out = ""
        changed_prometheus = False
        target = overlay.targets.get(host)
        try:
            self._mkdir(root)
            if target is not None and target.exporter == "install":
                self._mkdir(
                    Path(
                        target.textfile_directory or overlay.exporter.textfile_directory
                    )
                )
            for relative, text in render_host_files(overlay, host).items():
                wrote = self._write(root / relative, text)
                out += f"{'wrote' if wrote else 'unchanged'} {root / relative}\n"
                if wrote and relative in (PROMETHEUS_CONFIG, PROMETHEUS_RULES):
                    changed_prometheus = True
            units_overlay = root / UNITS_OVERLAY_NAME
            self._write(
                units_overlay,
                yaml.safe_dump(
                    render_container_units_overlay(overlay, host), sort_keys=False
                ),
            )
        except OSError as exc:
            return ModelObservabilityInstallResult(
                exit_code=1,
                stdout=out,
                stderr=f"cannot write under {root}: {type(exc).__name__}\n",
                uncovered_hosts=uncovered,
            )
        result = self._each_unit(overlay, host, units, "install", uncovered, prefix=out)
        if result.exit_code == 0 and changed_prometheus:
            reload_ = self.run(
                [
                    overlay.docker_binary,
                    "kill",
                    "--signal=HUP",
                    overlay.prometheus.container,
                ]
            )
            note = (
                f"reloaded {overlay.prometheus.container}\n"
                if reload_.returncode == 0
                else f"reload of {overlay.prometheus.container} failed (exit {reload_.returncode}): {reload_.stderr}\n"
            )
            return ModelObservabilityInstallResult(
                exit_code=result.exit_code or reload_.returncode,
                stdout=result.stdout + note,
                stderr=result.stderr,
                uncovered_hosts=uncovered,
            )
        return result

    def _each_unit(
        self,
        overlay: ModelObservabilityOverlay,
        host: str,
        units: list[str],
        verb: str,
        uncovered: tuple[str, ...],
        prefix: str = "",
    ) -> ModelObservabilityInstallResult:
        units_overlay = Path(overlay.config_root) / UNITS_OVERLAY_NAME
        out, err, code = prefix, "", 0
        for unit in units:
            done = self.run(
                [
                    self.python,
                    "-m",
                    CONTAINER_UNITS_MODULE,
                    verb,
                    "--host",
                    host,
                    "--unit",
                    unit,
                    "--overlay",
                    str(units_overlay),
                ]
            )
            out += f"== {verb} {unit} exit {done.returncode}\n{done.stdout}"
            err += done.stderr
            code = code or done.returncode
            if done.returncode and verb == "install":
                break
        return ModelObservabilityInstallResult(
            exit_code=code, stdout=out, stderr=err, uncovered_hosts=uncovered
        )

    def _readback(
        self,
        overlay: ModelObservabilityOverlay,
        names: list[str],
        uncovered: tuple[str, ...],
        excluded: tuple[str, ...] = (),
        emit_to_bus: bool = False,
    ) -> ModelObservabilityInstallResult:
        prom = overlay.prometheus
        base = f"http://{prom.address}:{prom.port}/api/v1/query"
        window = f"{overlay.grafana.reading_window_minutes}m"
        try:
            up = self._series(base, f'up{{job="{prom.job_name}"}}')
            age = self._series(
                base, f"time() - last_over_time(node_time_seconds[{window}])"
            )
        except (OSError, ValueError, KeyError) as exc:
            return ModelObservabilityInstallResult(
                exit_code=3,
                stderr=f"INDETERMINATE: Prometheus at {prom.address}:{prom.port} unread ({type(exc).__name__})\n",
                uncovered_hosts=uncovered,
            )
        lines: list[str] = []
        hosts: list[dict[str, object]] = []
        good = 0
        for name in names:
            if name in uncovered:
                lines.append(f"NO TARGET {name}")
                hosts.append(
                    {"host": name, "verdict": "NO TARGET", "age_seconds": None}
                )
                continue
            is_up, seconds = up.get(name), age.get(name)
            if is_up != 1.0 or seconds is None:
                lines.append(f"DOWN {name} up={is_up} age={seconds}")
                hosts.append({"host": name, "verdict": "DOWN", "age_seconds": seconds})
            elif seconds > overlay.max_reading_age_seconds:
                lines.append(f"STALE {name} age={seconds:.0f}s")
                hosts.append({"host": name, "verdict": "STALE", "age_seconds": seconds})
            else:
                good += 1
                lines.append(f"READ {name} up=1 age={seconds:.0f}s")
                hosts.append({"host": name, "verdict": "READ", "age_seconds": seconds})
        lines += [f"EXCLUDED {name} (a collaborator's machine)" for name in excluded]
        lines += self._top_processes(overlay, base, names)
        lines.append(
            f"COVERED {good} of {len(names)} lab_hosts rows "
            f"(reading at most {overlay.max_reading_age_seconds} s old)"
        )
        code = 0 if good == len(names) else 1
        stderr = ""
        if emit_to_bus:
            emitted = self._emit_reading(overlay, hosts, good)
            if emitted:
                code, stderr = max(code, 2), emitted
            else:
                lines.append("EMITTED the reading to the bus")
        return ModelObservabilityInstallResult(
            exit_code=code,
            stdout="\n".join(lines) + "\n",
            stderr=stderr,
            uncovered_hosts=uncovered,
        )

    def _emit_reading(
        self,
        overlay: ModelObservabilityOverlay,
        hosts: list[dict[str, object]],
        good: int,
    ) -> str:
        """Put one typed reading of every lab_hosts row on the bus; returns the refusal text, empty when it went."""
        read_at = self.now().isoformat()
        payload = {
            "read_at": read_at,
            "max_reading_age_seconds": overlay.max_reading_age_seconds,
            "job_name": overlay.prometheus.job_name,
            "covered": good,
            "total": len(hosts),
            "hosts": hosts,
        }
        try:
            done = self.emit(
                ModelEmitRequest(
                    event_type=READING_EVENT_TYPE,
                    payload=payload,
                    correlation_id=read_at,
                    partition_key=overlay.prometheus.job_name,
                )
            )
        except Exception as exc:  # The emit boundary refuses with a typed error; the reading stays printed.
            return f"EMIT-FAILED {type(exc).__name__}: {exc}\n"
        if not done.published:
            return "EMIT-SPOOLED the reading is queued, not yet published\n"
        return ""

    def _top_processes(
        self, overlay: ModelObservabilityOverlay, base: str, names: list[str]
    ) -> list[str]:
        """One line per host naming the process using the most CPU; informational, it never fails the readback."""
        if overlay.process_exporter is None:
            return []
        try:
            document = json.loads(
                self.get(
                    f"{base}?{urllib.parse.urlencode({'query': f'topk by (host)(1, {PROCESS_CPU})'})}"
                )
            )
            rows = {
                row["metric"]["host"]: (
                    row["metric"]["groupname"],
                    float(row["value"][1]),
                )
                for row in document["data"]["result"]
                if "host" in row["metric"] and "groupname" in row["metric"]
            }
        except (OSError, ValueError, KeyError):
            return ["TOP PROCESS unread"]
        return [
            f"TOP PROCESS {name} {rows[name][0]} cpu={rows[name][1]:.2f}"
            for name in names
            if name in rows
        ]

    def _series(self, base: str, query: str) -> dict[str, float]:
        document = json.loads(
            self.get(f"{base}?{urllib.parse.urlencode({'query': query})}")
        )
        if document["status"] != "success":
            raise ValueError("query did not succeed")
        return {
            row["metric"]["host"]: float(row["value"][1])
            for row in document["data"]["result"]
            if "host" in row["metric"]
        }

    @staticmethod
    def _mkdir(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o755)

    def _write(self, path: Path, text: str) -> bool:
        """Write ``text`` atomically when it differs; True when the file changed."""
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return False
        self._mkdir(path.parent)
        tmp = path.with_name(f".{path.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.chmod(0o644)
        tmp.replace(path)
        return True
