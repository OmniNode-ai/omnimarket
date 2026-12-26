# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerClientInstallResolve: the client install check before upload (OMN-27909).

RefusalError order: input checks, candidate build, candidate set, the rerun decision
(release), bootstrap, then the attempts. The first refusal is the answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tarfile
import tempfile
import tomllib
import zipfile
from collections.abc import Mapping
from email.parser import Parser
from pathlib import Path
from typing import NamedTuple

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.nodes.node_client_install_resolve_effect.container.container_client_install import (
    ContainerInstallResolve,
)
from omnimarket.nodes.node_client_install_resolve_effect.install_decisions import (
    answer_of_attempts,
    judge,
    normalize_name,
    pypi_decision,
)
from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    NO_REPORT,
    RUN_RECEIPT_NAME,
    EnumAttemptRole,
    EnumInstallAnswer,
    EnumInstaller,
    EnumInstallMode,
    ModelAttemptRecord,
    ModelCandidateFile,
    ModelCandidateManifest,
    ModelClientInstallRequest,
    ModelClientInstallResult,
    ModelInstallCheckConfig,
    ModelRunReceipt,
)

_STRIPPED_PREFIXES = ("PIP_", "PIPX_")
_STRIPPED_NAMES = (
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONUSERBASE",
    "XDG_CACHE_HOME",
    "VIRTUAL_ENV",
)


class RefusalError(Exception):
    def __init__(
        self,
        answer: EnumInstallAnswer,
        detail: str = "",
        *,
        build_exit_code: int | None = None,
        stderr_tail: str = "",
    ) -> None:
        super().__init__(f"{answer.value}: {detail}")
        self.answer = answer
        self.detail = detail
        self.build_exit_code = build_exit_code
        self.stderr_tail = stderr_tail


class Attempt(NamedTuple):
    """One planned attempt: where it runs and with which interpreter."""

    interpreter: str
    installer: EnumInstaller
    directory: Path
    python: str
    pipx: str


def installer_environment(
    base: Mapping[str, str], config: ModelInstallCheckConfig, directory: Path
) -> dict[str, str]:
    env = {
        key: value
        for key, value in base.items()
        if not key.startswith(_STRIPPED_PREFIXES) and key not in _STRIPPED_NAMES
    }
    env.update(
        HOME=str(directory / "home"),
        PIP_CONFIG_FILE="/dev/null",
        PIP_INDEX_URL=config.index_url,
        PIPX_HOME=str(directory / "pipx-home"),
        PIPX_BIN_DIR=str(directory / "pipx-bin"),
        PIPX_SHARED_LIBS=str(directory / "pipx-shared"),
    )
    return env


def build_environment(base: Mapping[str, str]) -> dict[str, str]:
    env = {k: v for k, v in base.items() if not k.startswith("UV_")}
    env["UV_NO_CONFIG"] = "1"
    return env


def install_command(
    attempt: Attempt,
    role: EnumAttemptRole,
    *,
    version: str,
    candidate_dir: Path,
    index_cutoff: str,
    config: ModelInstallCheckConfig,
) -> tuple[str, ...]:
    spec = config.project_name
    if role is EnumAttemptRole.CONTROL:
        spec = f"{spec}=={version}"
    report = str(attempt.directory / role.value / "report.json")
    cutoff = ["--uploaded-prior-to", index_cutoff] if index_cutoff else []
    common = ["--report", report, "--find-links", str(candidate_dir)]
    if attempt.installer is EnumInstaller.PIP:
        return (
            attempt.python,
            "-m",
            "pip",
            "install",
            "-vv",
            "--no-cache-dir",
            "--index-url",
            config.index_url,
            *common,
            *cutoff,
            spec,
        )
    pip_args = " ".join([*common, "--no-cache-dir", "-vv", *cutoff])
    return (
        attempt.pipx,
        "install",
        "--verbose",
        "--python",
        attempt.python,
        "--backend",
        "pip",
        "--cooldown",
        "0",
        "--index-url",
        config.index_url,
        f"--pip-args={pip_args}",
        spec,
    )


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _metadata_of(path: Path) -> tuple[str, str]:
    """Name and version from the wheel's METADATA or the sdist's PKG-INFO."""
    text = ""
    try:
        if path.name.endswith(".whl"):
            with zipfile.ZipFile(path) as wheel:
                for name in wheel.namelist():
                    if name.count("/") == 1 and name.endswith(".dist-info/METADATA"):
                        text = wheel.read(name).decode("utf-8")
        else:
            with tarfile.open(path) as sdist:
                for member in sdist.getmembers():
                    if (
                        member.name.count("/") == 1
                        and member.name.endswith("/PKG-INFO")
                        and (handle := sdist.extractfile(member)) is not None
                    ):
                        text = handle.read().decode("utf-8")
    except (OSError, zipfile.BadZipFile, tarfile.TarError, UnicodeDecodeError):
        return "", ""
    message = Parser().parsestr(text)
    return str(message.get("Name", "")), str(message.get("Version", ""))


def check_candidate(
    dist: Path, version: str, config: ModelInstallCheckConfig
) -> ModelCandidateManifest:
    """``dist/*.whl`` plus ``dist/*.tar.gz`` is exactly one wheel and one sdist of the version."""
    wheels = sorted(p for p in dist.glob("*.whl") if not p.name.startswith("."))
    sdists = sorted(p for p in dist.glob("*.tar.gz") if not p.name.startswith("."))
    if not wheels or not sdists:
        raise RefusalError(
            EnumInstallAnswer.CANDIDATE_INCOMPLETE,
            f"{len(wheels)} wheel(s) and {len(sdists)} sdist(s) in {dist}",
        )
    for group in (wheels, sdists):
        if len(group) > 1:
            expected = f"-{version}"
            extra = next((p for p in group if expected not in p.name), group[-1]).name
            raise RefusalError(EnumInstallAnswer.UNEXPECTED_ARTIFACT, extra)
    project = normalize_name(config.project_name)
    for path in (wheels[0], sdists[0]):
        if path.name.endswith(".whl"):
            parts = path.name.split("-")
            file_name, file_version = parts[0], parts[1] if len(parts) > 1 else ""
        else:
            file_name, _, file_version = path.name.removesuffix(".tar.gz").rpartition(
                "-"
            )
        name, metadata_version = _metadata_of(path)
        if (
            normalize_name(file_name) != project
            or normalize_name(name) != project
            or file_version != version
            or metadata_version != version
        ):
            raise RefusalError(
                EnumInstallAnswer.CANDIDATE_METADATA_MISMATCH,
                f"{path.name}: metadata {name} {metadata_version}; expected "
                f"{config.project_name} {version}",
            )
    return ModelCandidateManifest(
        wheel=ModelCandidateFile(name=wheels[0].name, sha256=sha256_of(wheels[0])),
        sdist=ModelCandidateFile(name=sdists[0].name, sha256=sha256_of(sdists[0])),
    )


def _project_version(pyproject: Path) -> str:
    try:
        return str(tomllib.loads(pyproject.read_text("utf-8"))["project"]["version"])
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return ""


def _tail(text: str) -> str:
    return "\n".join(text.splitlines()[-50:])


class HandlerClientInstallResolve:
    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelClientInstallRequest) -> ModelClientInstallResult:
        bindings = self._container.get_service(ContainerInstallResolve)
        self._runtime = bindings.runtime
        self._config = bindings.config
        receipts = self._receipts_dir(request)
        # These two refusals write nothing anywhere.
        if receipts is None:
            return self._unwritten(EnumInstallAnswer.LAB_UNIT_MISSING)
        if receipts.exists() and (not receipts.is_dir() or any(receipts.iterdir())):
            return self._unwritten(EnumInstallAnswer.RECEIPTS_DIR_NOT_EMPTY)
        # pipx refuses a PIPX_HOME under a group- or world-writable directory.
        old_umask = os.umask(0o022)
        try:
            return self._check(request, receipts.resolve())
        finally:
            os.umask(old_umask)

    def _check(
        self, request: ModelClientInstallRequest, receipts: Path
    ) -> ModelClientInstallResult:
        invocation_id = str(request.correlation_id)
        receipts.mkdir(parents=True, exist_ok=True)

        state: dict[str, object] = {}
        records: tuple[ModelAttemptRecord, ...] = ()
        answer, detail = EnumInstallAnswer.PASS, ""
        build_exit: int | None = None
        stderr_tail = ""
        with tempfile.TemporaryDirectory(prefix="client-install-") as scratch_name:
            scratch = Path(scratch_name).resolve()
            try:
                version, dist = self._candidate_source(request, scratch, state)
                state["effective_version"] = version
                manifest = check_candidate(dist, version, self._config)
                state["manifest"] = manifest
                candidate_dir = self._candidate_dir(dist, manifest, scratch)
                if request.mode is EnumInstallMode.RELEASE:
                    self._rerun_decision(version, manifest)
                attempts = self._bootstrap(scratch)
                records = self._attempt(
                    request, attempts, version, manifest, candidate_dir, receipts
                )
                answer, detail = answer_of_attempts(records, self._config.interpreters)
            except RefusalError as refusal:
                answer, detail = refusal.answer, refusal.detail
                build_exit, stderr_tail = refusal.build_exit_code, refusal.stderr_tail

        exit_code = (
            0 if answer in (EnumInstallAnswer.PASS, EnumInstallAnswer.RESUME) else 1
        )
        run_receipt = ModelRunReceipt(
            mode=request.mode,
            answer=answer,
            exit_code=exit_code,
            detail=detail,
            invocation_id=invocation_id,
            lab_work_unit_id=request.lab_work_unit_id,
            lab_work_sha=request.lab_work_sha,
            source_sha=str(state.get("source_sha", request.source_sha)),
            index_cutoff=request.index_cutoff,
            pull_request_number=request.pull_request_number,
            effective_version=str(state.get("effective_version", "")),
            manifest=state.get("manifest"),
            build_exit_code=build_exit,
            stderr_tail=stderr_tail,
        )
        (receipts / RUN_RECEIPT_NAME).write_text(
            run_receipt.model_dump_json(indent=2), encoding="utf-8"
        )
        return ModelClientInstallResult(
            answer=answer,
            exit_code=exit_code,
            detail=detail,
            receipts_dir=str(receipts),
            run_receipt=run_receipt,
            attempts=records,
        )

    def _unwritten(self, answer: EnumInstallAnswer) -> ModelClientInstallResult:
        return ModelClientInstallResult(answer=answer, exit_code=1)

    def _receipts_dir(self, request: ModelClientInstallRequest) -> Path | None:
        if request.mode is EnumInstallMode.RELEASE:
            return Path(request.receipts_dir)
        if not request.lab_work_unit_id:
            return None
        if request.mode is EnumInstallMode.PULL_REQUEST:
            if not request.lab_work_sha:
                return None
            identity = f"pr{request.pull_request_number}"
        else:
            identity = request.expected_version
        name = f"{request.mode.value}-{identity}-{request.lab_work_unit_id}"
        return Path(request.home_dir) / ".local/state/onex/client-install-check" / name

    def _candidate_source(
        self,
        request: ModelClientInstallRequest,
        scratch: Path,
        state: dict[str, object],
    ) -> tuple[str, Path]:
        """The effective version and the directory holding the candidate files."""
        if request.mode is EnumInstallMode.RELEASE:
            version = _project_version(Path(request.pyproject_path))
            if not version or request.tag != f"{self._config.project_name}-v{version}":
                raise RefusalError(
                    EnumInstallAnswer.TAG_MISMATCH,
                    f"tag {request.tag!r} does not match version {version!r}",
                )
            return version, Path(request.dist_dir)

        replay = request.mode is EnumInstallMode.REPLAY
        commit = request.source_sha if replay else request.lab_work_sha
        repo = Path(request.repo_root)
        if replay:
            commit = self._git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}")
            self._git(repo, "merge-base", "--is-ancestor", commit, "HEAD")
            state["source_sha"] = commit
        export = scratch / "export"
        export.mkdir()
        archive = scratch / "export.tar"
        self._git(
            repo,
            "archive",
            "--format=tar",
            f"--output={archive}",
            commit,
            self._config.package_dir,
            refusal=EnumInstallAnswer.CANDIDATE_BUILD_FAILED,
        )
        with tarfile.open(archive) as tar:
            tar.extractall(export, filter="data")
        package = export / self._config.package_dir
        version = _project_version(package / "pyproject.toml")
        if replay and version != request.expected_version:
            raise RefusalError(
                EnumInstallAnswer.VERSION_MISMATCH,
                f"{commit} holds {version!r}, not {request.expected_version!r}",
            )
        if not replay:
            public = version
            version = f"{public}+pr{request.pull_request_number}"
            pyproject = package / "pyproject.toml"
            pyproject.write_text(
                pyproject.read_text("utf-8").replace(
                    f'version = "{public}"', f'version = "{version}"', 1
                ),
                encoding="utf-8",
            )
        dist = scratch / "dist"
        built = self._runtime.run(
            ["uv", "build", "--out-dir", str(dist), str(package)],
            env=build_environment(self._runtime.environment()),
            timeout=self._config.attempt_timeout_seconds,
        )
        if built.exit_code != 0:
            raise RefusalError(
                EnumInstallAnswer.CANDIDATE_BUILD_FAILED,
                f"uv build exited {built.exit_code}",
                build_exit_code=built.exit_code,
                stderr_tail=_tail(built.stderr),
            )
        dist.mkdir(exist_ok=True)
        return version, dist

    def _git(
        self,
        repo: Path,
        *args: str,
        refusal: EnumInstallAnswer = EnumInstallAnswer.SOURCE_NOT_ANCESTOR,
    ) -> str:
        done = self._runtime.run(
            ["git", "-C", str(repo), *args],
            env=self._runtime.environment(),
            timeout=self._config.attempt_timeout_seconds,
        )
        if done.exit_code != 0:
            raise RefusalError(refusal, f"git {args[0]} exited {done.exit_code}")
        return done.stdout.strip()

    def _candidate_dir(
        self, dist: Path, manifest: ModelCandidateManifest, scratch: Path
    ) -> Path:
        """A fresh directory holding only the validated pair; installers never see dist/."""
        target = scratch / "candidate"
        target.mkdir()
        for item in (manifest.wheel, manifest.sdist):
            shutil.copyfile(dist / item.name, target / item.name)
            if sha256_of(target / item.name) != item.sha256:
                raise RefusalError(EnumInstallAnswer.CANDIDATE_INCOMPLETE, item.name)
        return target

    def _rerun_decision(self, version: str, manifest: ModelCandidateManifest) -> None:
        url = self._config.json_url_template.format(
            distribution=self._config.project_name, version=version
        )
        status, body = self._runtime.fetch(
            url, timeout=self._config.lookup_timeout_seconds
        )
        answer = pypi_decision(status, body, manifest)
        if answer is not None:
            raise RefusalError(answer, f"{url} answered {status}")

    def _bootstrap(self, scratch: Path) -> list[Attempt]:
        """Every attempt's environment, at the configured resolver versions."""
        config = self._config
        system, machine = self._runtime.host()
        if (system, machine) != (config.platform_sys, config.platform_machine):
            raise RefusalError(
                EnumInstallAnswer.PLATFORM_MISMATCH, f"{system} {machine}"
            )
        base = self._runtime.environment()
        uv_env = installer_environment(base, config, scratch / "uv")
        uv_env["HOME"] = base.get("HOME", str(scratch))

        def must(argv: list[str], env: Mapping[str, str]) -> str:
            done = self._runtime.run(
                argv, env=env, timeout=self._config.attempt_timeout_seconds
            )
            if done.exit_code != 0:
                raise RefusalError(
                    EnumInstallAnswer.RESOLVER_BOOTSTRAP_FAILED,
                    f"{' '.join(argv[:4])} exited {done.exit_code}",
                    stderr_tail=_tail(done.stderr),
                )
            return done.stdout.strip()

        def venv(python: str, directory: Path, env: Mapping[str, str]) -> str:
            must([python, "-m", "venv", str(directory)], env)
            inner = str(directory / "bin" / "python")
            pin = f"pip=={config.pip_version}"
            must([inner, "-m", "pip", "install", "--no-cache-dir", pin], env)
            return inner

        must(["uv", "python", "install", *config.interpreters], uv_env)
        pythons = {
            version: must(
                ["uv", "python", "find", "--managed-python", "--no-project", version],
                uv_env,
            )
            for version in config.interpreters
        }
        pipx_dir = scratch / "pipx-bootstrap"
        pipx_env = installer_environment(base, config, pipx_dir)
        pipx_python = venv(pythons[config.interpreters[0]], pipx_dir / "venv", pipx_env)
        pin = f"pipx=={config.pipx_version}"
        must([pipx_python, "-m", "pip", "install", "--no-cache-dir", pin], pipx_env)
        pipx = str(pipx_dir / "venv" / "bin" / "pipx")

        return [
            Attempt(
                interpreter,
                installer,
                scratch / f"py{interpreter}-{installer.value}",
                pythons[interpreter],
                pipx,
            )
            for interpreter in config.interpreters
            for installer in EnumInstaller
        ]

    def _environment_for(
        self, attempt: Attempt, role: EnumAttemptRole
    ) -> dict[str, str]:
        """A fresh environment per attempt, so none sees a client another installed."""
        directory = attempt.directory / role.value
        env = installer_environment(
            self._runtime.environment(), self._config, directory
        )
        (directory / "home").mkdir(parents=True)
        return env

    def _attempt(
        self,
        request: ModelClientInstallRequest,
        attempts: list[Attempt],
        version: str,
        manifest: ModelCandidateManifest,
        candidate_dir: Path,
        receipts: Path,
    ) -> tuple[ModelAttemptRecord, ...]:
        replay = request.mode is EnumInstallMode.REPLAY
        roles = (
            (EnumAttemptRole.CONTROL, EnumAttemptRole.UNPINNED)
            if replay
            else (EnumAttemptRole.INSTALL,)
        )
        # Bootstrap every environment before the first install (step 5 precedes step 6).
        ready = [
            (attempt, role, self._resolver_environment(attempt, role))
            for attempt in attempts
            for role in roles
        ]
        records: list[ModelAttemptRecord] = []
        control_failed = False
        for attempt, role, (bound, env) in ready:
            command = install_command(
                bound,
                role,
                version=version,
                candidate_dir=candidate_dir,
                index_cutoff=request.index_cutoff if replay else "",
                config=self._config,
            )
            pipx = attempt.installer is EnumInstaller.PIPX
            record = ModelAttemptRecord(
                interpreter=attempt.interpreter,
                installer=attempt.installer,
                role=role,
                command=command,
                invocation_id=str(request.correlation_id),
                lab_work_unit_id=request.lab_work_unit_id,
                lab_work_sha=request.lab_work_sha,
                effective_version=version,
                manifest=manifest,
                index_url=self._config.index_url,
                configured_pip_version=self._config.pip_version,
                configured_pipx_version=self._config.pipx_version,
                index_cutoff=request.index_cutoff if replay else "",
                source_sha=request.source_sha if replay else "",
                pull_request_number=request.pull_request_number,
                pipx_version=self._config.pipx_version if pipx else "not_applicable",
                backend="pip" if pipx else "not_applicable",
            )
            if role is EnumAttemptRole.UNPINNED and control_failed:
                records.append(
                    record.model_copy(
                        update={
                            "executed": False,
                            "not_run_reason": "its discovery control failed",
                        }
                    )
                )
                continue
            done = self._runtime.run(
                command, env=env, timeout=self._config.attempt_timeout_seconds
            )
            record = self._keep_evidence(
                record.model_copy(
                    update={
                        "exit_code": done.exit_code,
                        "stderr_tail": _tail(done.stderr),
                    }
                ),
                done.stdout + done.stderr,
                bound.directory / role.value / "report.json",
                receipts / f"py{attempt.interpreter}-{attempt.installer.value}",
            )
            if role is EnumAttemptRole.CONTROL:
                control_failed = record.verdict is not EnumInstallAnswer.PASS
            records.append(record)
        for interpreter in self._config.interpreters:
            for installer in EnumInstaller:
                group = [
                    r.model_dump(mode="json")
                    for r in records
                    if r.interpreter == interpreter and r.installer is installer
                ]
                (
                    receipts / f"receipt-py{interpreter}-{installer.value}.json"
                ).write_text(json.dumps(group, indent=2), encoding="utf-8")
        return tuple(records)

    def _resolver_environment(
        self, attempt: Attempt, role: EnumAttemptRole
    ) -> tuple[Attempt, dict[str, str]]:
        """The attempt's own venv (pip) or shared pip environment (pipx)."""
        env = self._environment_for(attempt, role)
        directory = attempt.directory / role.value
        config = self._config
        pin = f"pip=={config.pip_version}"

        def must(argv: list[str]) -> str:
            done = self._runtime.run(
                argv, env=env, timeout=self._config.attempt_timeout_seconds
            )
            if done.exit_code != 0:
                raise RefusalError(
                    EnumInstallAnswer.RESOLVER_BOOTSTRAP_FAILED,
                    f"{' '.join(argv[:4])} exited {done.exit_code}",
                    stderr_tail=_tail(done.stderr),
                )
            return done.stdout.strip()

        if attempt.installer is EnumInstaller.PIP:
            must([attempt.python, "-m", "venv", str(directory / "venv")])
            python = str(directory / "venv" / "bin" / "python")
            must([python, "-m", "pip", "install", "--no-cache-dir", pin])
            return attempt._replace(python=python), env
        observed = must([attempt.pipx, "--version"])
        if observed != config.pipx_version:
            raise RefusalError(
                EnumInstallAnswer.RESOLVER_DRIFT,
                f"pipx --version is {observed!r}, not {config.pipx_version}",
            )
        must([attempt.pipx, "upgrade-shared", f"--pip-args={pin}"])
        shared = str(Path(env["PIPX_SHARED_LIBS"]) / "bin" / "python")
        words = must([shared, "-m", "pip", "--version"]).split()
        if words[1:2] != [config.pip_version]:
            raise RefusalError(
                EnumInstallAnswer.RESOLVER_DRIFT,
                f"pipx's shared pip is {words[1:2]}, not {config.pip_version}",
            )
        return attempt, env

    def _keep_evidence(
        self, record: ModelAttemptRecord, log: str, report: Path, target: Path
    ) -> ModelAttemptRecord:
        """Keep the report and full log beside the record, then judge from them."""
        target = target / record.role.value
        target.mkdir(parents=True)
        log_path = target / "installer.log"
        log_path.write_text(log, encoding="utf-8")
        report_text: str | None = None
        report_sha = NO_REPORT
        if report.is_file():
            shutil.copyfile(report, target / "report.json")
            report_text = report.read_text("utf-8", errors="replace")
            report_sha = sha256_of(report)
        return judge(
            record.model_copy(
                update={
                    "report_path": str(report),
                    "report_sha256": report_sha,
                    "log_path": str(log_path),
                    "log_sha256": sha256_of(log_path),
                }
            ),
            report_text,
            log_path.read_text("utf-8"),
            self._config,
        )
