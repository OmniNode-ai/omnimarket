# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer-machine collectors: the guide's own install line run in a clean tool environment, then measured (OMN-26044).

``CleanInstallCustomerMachine`` is a customer machine whose surface (C17), dashboard (C30), delegation run and routing walk
(C13 and C14, OMN-26043) collectors are real. A fresh tool environment is a temporary
directory: its own home, uv tool directory and tool bin directory, a PATH holding only ``uv`` and the system directories, and
none of the registry-root variables, so the install lands where a customer's would and nothing the host carries stands in
for it. The measuring half runs inside that environment (``clean_machine_driver``); this module only reads the guide and the
registry, runs the commands and builds the observation the pure grader reads.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from omnimarket.handlers.routing.delegation_check_responder_chain import (
    ModelChainResolution,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers import (
    clean_dashboard_driver,
    clean_delegation_driver,
    clean_machine_driver,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.grade_customer_guide import (
    InstallLine,
    audit_customer_surface,
    guide_leads_with_local,
    install_lines,
    interpreter_matches,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    CheckId,
    ModelBrokenCommandCase,
    ModelDashboardObservation,
    ModelDelegateObservation,
    ModelRoutingCollection,
    ModelSurfaceObservation,
)
from omnimarket.nodes.node_delegation_check_probe_effect.protocols.protocol_delegation_check import (
    CollectorAbsentError,
)

GUIDE_REPO = "knowledge_base"
GUIDE_REF = "origin/main"
GUIDE_PATH = "guides/onex-plugin-quickstart.md"
REGISTRY_REPO = "omniclaude"
REGISTRY_REF = "origin/dev"
REGISTRY_PATH = "scripts/skill_monorepo_ref_patterns.json"
TOOL_PACKAGES = ("omnibase-core", "omnibase-infra", "omnimarket")
SYSTEM_PATH = ("/usr/bin", "/bin")
#: The only host variables a clean environment keeps: how to reach the package index through a proxy or a private CA.
PASSTHROUGH_ENV = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
)
INSTALL_TIMEOUT_S = 900
DRIVER_TIMEOUT_S = 900
SOURCE_TIMEOUT_S = 60


@dataclass(frozen=True)
class FallThroughKey:
    """The declared credential path of the fall-through leg: the NAME the key rides under, and how to read its value."""

    env_name: str
    secret_ref: str
    model: str | None
    resolve: Callable[[], str | None]


@dataclass(frozen=True)
class CommandResult:
    rc: int | None
    stdout: str
    stderr: str


class ProtocolCommandRunner(Protocol):
    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path,
        timeout_s: float,
        stdin: str | None = None,
    ) -> CommandResult: ...


class SubprocessCommandHandler:
    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path,
        timeout_s: float,
        stdin: str | None = None,
    ) -> CommandResult:
        try:
            done = subprocess.run(
                list(argv),
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                env=dict(env),
                cwd=cwd,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return CommandResult(None, "", f"{type(exc).__name__}: {exc}")
        return CommandResult(done.returncode, done.stdout, done.stderr)


class ProtocolSurfaceSources(Protocol):
    """Where the guide and the internal-only pattern registry are read from. Raises ``CollectorAbsentError`` when unreadable."""

    def guide(self) -> tuple[str, str]: ...

    def registry(self) -> Mapping[str, Any]: ...


class GitCloneSurfaceSources:
    """Reads both from the registry root's clones at their landing branch: files, never a working tree, never GitHub."""

    def __init__(self, registry_root: Path) -> None:
        self._root = registry_root

    def _show(self, name: str, repo: str, ref: str, path: str) -> str:
        try:
            done = subprocess.run(
                ["git", "-C", str(self._root / repo), "show", f"{ref}:{path}"],
                capture_output=True,
                text=True,
                timeout=SOURCE_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CollectorAbsentError(name, f"{type(exc).__name__}: {exc}") from exc
        if done.returncode != 0 or not done.stdout:
            raise CollectorAbsentError(
                name,
                f"git show {ref}:{path} in {repo} exited {done.returncode}: {done.stderr.strip()[-300:]}",
            )
        return done.stdout

    def guide(self) -> tuple[str, str]:
        return GUIDE_PATH, self._show("guide_source", GUIDE_REPO, GUIDE_REF, GUIDE_PATH)

    def registry(self) -> Mapping[str, Any]:
        text = self._show(
            "pattern_registry", REGISTRY_REPO, REGISTRY_REF, REGISTRY_PATH
        )
        try:
            parsed = json.loads(text)
        except ValueError as exc:
            raise CollectorAbsentError("pattern_registry", f"not JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise CollectorAbsentError("pattern_registry", "not a JSON object")
        return parsed


def _output(result: Mapping[str, Any]) -> str:
    return f"{result.get('stdout') or ''}{result.get('stderr') or ''}"


def _rc(result: Mapping[str, Any] | None) -> int | None:
    rc = (result or {}).get("rc")
    return rc if isinstance(rc, int) else None


def observation_from_driver(
    *,
    line: InstallLine,
    install_rc: int | None,
    document: Mapping[str, Any],
    guide_name: str,
    guide_text: str,
    registry: Mapping[str, Any],
) -> ModelSurfaceObservation:
    """What the clean-machine run of C17 showed, from the driver's document and the two sources. Pure."""
    interp = document.get("interpreter") or {}
    version = (
        (interp.get("pyvenv_cfg") or {}).get("version_info")
        or interp.get("sys_version")
        or ""
    )
    commands = document.get("commands") or {}
    surface = document.get("cli_surface") or {}
    walked = surface.get("commands") or []
    findings, controls_held = audit_customer_surface(
        registry, walked, guide_name, guide_text
    )
    if surface.get("error"):
        findings = (*findings, f"floor|the CLI walk failed: {surface['error']}")
        controls_held = False
    broken = document.get("broken") or {}
    cases = tuple(
        ModelBrokenCommandCase(
            entry_point=str(case["entry_point"]),
            rc=_rc(case.get("result")) if _rc(case.get("result")) is not None else -1,
            output=_output(case.get("result") or {}),
        )
        for case in broken.get("cases") or []
    )
    return ModelSurfaceObservation(
        guides_lead_with_local=guide_leads_with_local(guide_text),
        install_rc=install_rc,
        install_interpreter_matches=interpreter_matches(line, version),
        help_answers=_rc(commands.get("version")) == 0
        and _rc(commands.get("delegate_help")) == 0,
        parameter_findings=findings,
        parameter_controls_caught=controls_held,
        operator_switch_env=broken.get("switch_env") or None,
        broken_ran_with_switch=bool(broken.get("ran_with_switch")),
        broken_before_rc=_rc(broken.get("before")),
        broken_after_rc=_rc(broken.get("after")),
        broken_cases=cases,
    )


def _tool_python_version(root: Path, package: str | None) -> str:
    """The ``version_info`` the install's own ``pyvenv.cfg`` records, or empty when it cannot be read."""
    cfg = root / "tool" / (package or "") / "pyvenv.cfg"
    try:
        lines = cfg.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for line in lines:
        key, sep, value = line.partition("=")
        if sep and key.strip() == "version_info":
            return value.strip()
    return ""


class CleanInstallCustomerMachine:
    def __init__(
        self,
        *,
        sources: ProtocolSurfaceSources,
        runner: ProtocolCommandRunner | None = None,
        uv: str | None = None,
        host_path: str | None = None,
        host_env: Mapping[str, str] | None = None,
        fall_through_key: FallThroughKey | None = None,
    ) -> None:
        self._sources = sources
        self._fall_through_key = fall_through_key
        self._runner = runner or SubprocessCommandHandler()
        self._uv = uv
        self._host_path = host_path
        process_env = os.environ  # ONEX_FLAG_EXEMPT: host environment of the run
        self._host_env = process_env if host_env is None else host_env
        self._versions: dict[str, str] = {}
        self._delegations: dict[tuple[str, str], dict[str, Any] | None] = {}
        self._install_rc = -1

    def run_delegation(
        self, check_id: CheckId, responder: ModelChainResolution
    ) -> ModelDelegateObservation:
        """One ``onex delegate`` through the customer path to the responder the chain chose, measured from outside."""
        record = self._delegate_record(responder)
        if record is None:
            return ModelDelegateObservation(rc=self._install_rc)
        fields = set(ModelDelegateObservation.model_fields)
        runner_entry = shutil.which("onex", path=self._host_path)
        return ModelDelegateObservation(
            **{k: v for k, v in record.items() if k in fields},
            runner_entry_path=runner_entry,
        )

    def run_fall_through(
        self, check_id: CheckId, resolution: ModelChainResolution
    ) -> ModelDelegateObservation:
        """One ``onex delegate`` on a clean profile whose local rungs are declared unreachable for this run only.

        The key is read through the declared secret reference and enters the clean machine under the declared variable name;
        the driver stores it with the install's own ``onex secret set`` and drops it from the delegate's environment. No value
        is returned, logged or written to a record.
        """
        if self._fall_through_key is None:
            raise CollectorAbsentError(
                "fall_through_setting",
                "the overlay declares no fall_through setting, so no credential path is known",
            )
        if not self._fall_through_key.model:
            raise CollectorAbsentError(
                "fall_through_model",
                "the fall_through setting names no provider model, and `onex secret set` refuses a provider key with none chosen",
            )
        value = self._fall_through_key.resolve()
        if not value:
            raise CollectorAbsentError(
                "openrouter_credential",
                "the declared secret reference resolves to no value on this host",
            )
        guide_name, guide_text = self._sources.guide()
        lines = install_lines(guide_text)
        usable = lines[0] if len(lines) == 1 else None
        if usable is None or usable.argv is None:
            raise CollectorAbsentError(
                "install_line",
                f"{guide_name} carries no single runnable install line for the fall-through run",
            )
        uv = self._find_uv()
        with tempfile.TemporaryDirectory(prefix="c13-fall-") as tmp:
            root = Path(tmp)
            env = self._clean_env(root, uv)
            if shutil.which("onex", path=env["PATH"]):
                raise CollectorAbsentError(
                    "clean_machine", "an onex already resolves on the clean PATH"
                )
            install = self._runner.run(
                usable.argv, env=env, cwd=root, timeout_s=INSTALL_TIMEOUT_S
            )
            if install.rc != 0:
                return ModelDelegateObservation(
                    rc=install.rc if install.rc is not None else -1
                )
            python = root / "tool" / (usable.package or "") / "bin" / "python"
            drove = self._runner.run(
                [
                    str(python),
                    "-",
                    "--onex",
                    str(root / "bin" / "onex"),
                    "--fall-through",
                    "--key-env",
                    self._fall_through_key.env_name,
                    "--secret-ref",
                    self._fall_through_key.secret_ref,
                    "--model",
                    self._fall_through_key.model,
                ],
                env={**env, self._fall_through_key.env_name: value},
                cwd=root,
                timeout_s=DRIVER_TIMEOUT_S,
                stdin=Path(clean_delegation_driver.__file__).read_text(
                    encoding="utf-8"
                ),
            )
        try:
            document: dict[str, Any] = json.loads(drove.stdout)
        except ValueError as exc:
            raise CollectorAbsentError(
                "clean_delegation_driver",
                f"the in-machine driver produced no record (rc {drove.rc}): {drove.stderr.strip().replace(value, '***')[-500:]} ({exc})",
            ) from exc
        fields = set(ModelDelegateObservation.model_fields)
        return ModelDelegateObservation(
            **{k: v for k, v in document.items() if k in fields}
        )

    def collect_routing(
        self, responder: ModelChainResolution
    ) -> ModelRoutingCollection:
        """The routing walk of the same clean machine run that made the delegation."""
        record = self._delegate_record(responder)
        if record is None:
            return ModelRoutingCollection()
        return ModelRoutingCollection(**(record.get("routing") or {}))

    def versions(self) -> dict[str, str]:
        return dict(self._versions)

    def _find_uv(self) -> str:
        found = self._uv or shutil.which("uv", path=self._host_path)
        if not found:
            raise CollectorAbsentError(
                "uv", "uv, the guide's one prerequisite, is not on this host"
            )
        return found

    def _clean_env(self, root: Path, uv: str) -> dict[str, str]:
        bin_dir = root / "uv-bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "uv").symlink_to(uv)
        env = {k: self._host_env[k] for k in PASSTHROUGH_ENV if k in self._host_env}
        env.update(
            {
                "HOME": str(root / "home"),
                "UV_TOOL_DIR": str(root / "tool"),
                "UV_TOOL_BIN_DIR": str(root / "bin"),
                "PATH": os.pathsep.join([str(bin_dir), *SYSTEM_PATH]),
                "LANG": "C.UTF-8",
            }
        )
        (root / "home").mkdir()
        return env

    def _delegate_record(
        self, responder: ModelChainResolution
    ) -> dict[str, Any] | None:
        """The in-machine record of one delegation run, made once per responder; None when the install did not complete."""
        if not responder.base_url or not responder.served_model:
            raise CollectorAbsentError(
                "delegation_model",
                "no local responder to set the clean profile up with",
            )
        key = (responder.base_url, responder.served_model)
        if key in self._delegations:
            return self._delegations[key]
        guide_name, guide_text = self._sources.guide()
        lines = install_lines(guide_text)
        usable = lines[0] if len(lines) == 1 else None
        if usable is None or usable.argv is None:
            raise CollectorAbsentError(
                "install_line",
                f"{guide_name} carries no single runnable install line for the delegation run",
            )
        uv = self._find_uv()
        with tempfile.TemporaryDirectory(prefix="c13-clean-") as tmp:
            root = Path(tmp)
            env = self._clean_env(root, uv)
            if shutil.which("onex", path=env["PATH"]):
                raise CollectorAbsentError(
                    "clean_machine", "an onex already resolves on the clean PATH"
                )
            install = self._runner.run(
                usable.argv, env=env, cwd=root, timeout_s=INSTALL_TIMEOUT_S
            )
            if install.rc != 0:
                self._install_rc = install.rc if install.rc is not None else -1
                self._delegations[key] = None
                return None
            python = root / "tool" / (usable.package or "") / "bin" / "python"
            drove = self._runner.run(
                [
                    str(python),
                    "-",
                    "--onex",
                    str(root / "bin" / "onex"),
                    "--url",
                    responder.base_url,
                    "--model",
                    responder.served_model,
                    "--packages",
                    *TOOL_PACKAGES,
                ],
                env=env,
                cwd=root,
                timeout_s=DRIVER_TIMEOUT_S,
                stdin=Path(clean_delegation_driver.__file__).read_text(
                    encoding="utf-8"
                ),
            )
        try:
            document: dict[str, Any] = json.loads(drove.stdout)
        except ValueError as exc:
            raise CollectorAbsentError(
                "clean_delegation_driver",
                f"the in-machine driver produced no record (rc {drove.rc}): {drove.stderr.strip()[-500:]} ({exc})",
            ) from exc
        self._versions = {
            str(k): str(v) for k, v in (document.get("versions") or {}).items()
        }
        self._delegations[key] = document
        return document

    def collect_surface(self) -> ModelSurfaceObservation:
        guide_name, guide_text = self._sources.guide()
        registry = self._sources.registry()
        lines = install_lines(guide_text)
        leads = guide_leads_with_local(guide_text)
        usable = lines[0] if len(lines) == 1 else None
        if usable is None or usable.argv is None:
            # The guide's own line is what is graded: no single runnable line is an install that did not happen, never an
            # absent collector.
            why = (
                usable.refusal
                if usable is not None
                else f"the guide carries {len(lines)} install lines, not one"
            )
            return ModelSurfaceObservation(
                guides_lead_with_local=leads,
                parameter_findings=(f"floor|{why}",),
            )
        uv = self._find_uv()
        with tempfile.TemporaryDirectory(prefix="c17-clean-") as tmp:
            root = Path(tmp)
            env = self._clean_env(root, uv)
            if shutil.which("onex", path=env["PATH"]):
                raise CollectorAbsentError(
                    "clean_machine", "an onex already resolves on the clean PATH"
                )
            install = self._runner.run(
                usable.argv, env=env, cwd=root, timeout_s=INSTALL_TIMEOUT_S
            )
            if install.rc != 0:
                return ModelSurfaceObservation(
                    guides_lead_with_local=leads,
                    install_rc=install.rc,
                    parameter_findings=(
                        f"floor|the install exited {install.rc}: {install.stderr.strip()[-300:]}",
                    ),
                )
            if not (root / "bin" / "onex").exists():
                # The line exited 0 but linked no onex: the guide installs a package that declares no launcher. That is the
                # product's install line, named once, never three clauses read off a driver that could not start onex.
                return ModelSurfaceObservation(
                    guides_lead_with_local=leads,
                    install_rc=install.rc,
                    install_linked_onex=False,
                    install_interpreter_matches=interpreter_matches(
                        usable, _tool_python_version(root, usable.package)
                    ),
                    parameter_findings=(
                        f"floor|the install put no onex on PATH: `{usable.package}` installed with rc 0 but declares no onex launcher",
                    ),
                )
            python = root / "tool" / (usable.package or "") / "bin" / "python"
            drove = self._runner.run(
                [
                    str(python),
                    "-",
                    "--onex",
                    str(root / "bin" / "onex"),
                    "--packages",
                    *TOOL_PACKAGES,
                ],
                env=env,
                cwd=root,
                timeout_s=DRIVER_TIMEOUT_S,
                stdin=Path(clean_machine_driver.__file__).read_text(encoding="utf-8"),
            )
        try:
            document = json.loads(drove.stdout)
        except ValueError as exc:
            raise CollectorAbsentError(
                "clean_machine_driver",
                f"the in-machine driver produced no record (rc {drove.rc}): {drove.stderr.strip()[-500:]} ({exc})",
            ) from exc
        self._versions = {
            str(k): str(v) for k, v in (document.get("versions") or {}).items()
        }
        return observation_from_driver(
            line=usable,
            install_rc=install.rc,
            document=document,
            guide_name=guide_name,
            guide_text=guide_text,
            registry=registry,
        )

    def collect_dashboard(
        self, responder: ModelChainResolution
    ) -> ModelDashboardObservation:
        """C30: the customer path to the dashboard on a clean profile, measured. No token value leaves the machine."""
        if not responder.base_url or not responder.served_model:
            raise CollectorAbsentError(
                "dashboard_model", "no local responder to set the clean profile up with"
            )
        guide_name, guide_text = self._sources.guide()
        lines = install_lines(guide_text)
        usable = lines[0] if len(lines) == 1 else None
        if usable is None or usable.argv is None:
            raise CollectorAbsentError(
                "install_line",
                f"{guide_name} carries no single runnable install line for the dashboard path",
            )
        uv = self._find_uv()
        with tempfile.TemporaryDirectory(prefix="c30-clean-") as tmp:
            root = Path(tmp)
            env = self._clean_env(root, uv)
            if shutil.which("onex", path=env["PATH"]):
                raise CollectorAbsentError(
                    "clean_machine", "an onex already resolves on the clean PATH"
                )
            install = self._runner.run(
                usable.argv, env=env, cwd=root, timeout_s=INSTALL_TIMEOUT_S
            )
            if install.rc != 0:
                return ModelDashboardObservation(install_rc=install.rc)
            python = root / "tool" / (usable.package or "") / "bin" / "python"
            drove = self._runner.run(
                [
                    str(python),
                    "-",
                    "--onex",
                    str(root / "bin" / "onex"),
                    "--url",
                    responder.base_url,
                    "--model",
                    responder.served_model,
                ],
                env=env,
                cwd=root,
                timeout_s=DRIVER_TIMEOUT_S,
                stdin=Path(clean_dashboard_driver.__file__).read_text(encoding="utf-8"),
            )
        try:
            document = json.loads(drove.stdout)
        except ValueError as exc:
            raise CollectorAbsentError(
                "clean_dashboard_driver",
                f"the in-machine driver produced no record (rc {drove.rc}): {drove.stderr.strip()[-500:]} ({exc})",
            ) from exc
        return ModelDashboardObservation(install_rc=install.rc, **document)
