# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Decisions of node_client_install_resolve_effect over recorded reports and logs (OMN-27909).

The pip log excerpts and the report shape in ``fixtures/`` were recorded from real
pip 26.3.1 and pipx 1.21.8 runs on a Linux x86_64 host. The runtime below is a
fake of the node's injected effects; no installer and no network runs here.
"""

from __future__ import annotations

import io
import json
import shutil
import tarfile
import uuid
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_client_install_resolve_effect.container.container_client_install import (
    create_client_install_container,
    load_install_check_config,
)
from omnimarket.nodes.node_client_install_resolve_effect.handlers.handler_client_install_resolve import (
    HandlerClientInstallResolve,
)
from omnimarket.nodes.node_client_install_resolve_effect.install_archive_check import (
    check_pull_request_archive,
    check_replay_archive,
    render_command,
)
from omnimarket.nodes.node_client_install_resolve_effect.install_decisions import (
    index_page_fetched,
    pypi_decision,
)
from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    EnumInstallAnswer as Answer,
)
from omnimarket.nodes.node_client_install_resolve_effect.models.model_client_install import (
    EnumInstallMode,
    ModelCandidateFile,
    ModelCandidateManifest,
    ModelClientInstallRequest,
    ModelClientInstallResult,
)
from omnimarket.nodes.node_client_install_resolve_effect.protocols.client_install_runtime import (
    ProcessResult,
)
from omnimarket.nodes.node_client_install_resolve_effect.runtime_client_install_resolve import (
    build_request,
    report,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"
CONFIG = load_install_check_config()
PERMITTED = json.loads((FIXTURES / "permitted_commands.json").read_text("utf-8"))
RECORDED = json.loads((FIXTURES / "pip-26.3.1-report.json").read_text("utf-8"))
FETCHED = (FIXTURES / "pip-26.3.1-client-page-fetched.txt").read_text("utf-8")
UNREACHABLE = (
    (FIXTURES / "pip-26.3.1-client-page-unreachable.txt")
    .read_text("utf-8")
    .replace("http://127.0.0.1:9/simple/", CONFIG.index_url)
)
HEAD = "a" * 40


def _wheel(path: Path, version: str, name: str = "omninode-onex") -> None:
    with zipfile.ZipFile(path, "w") as wheel:
        info = zipfile.ZipInfo(f"omninode_onex-{version}.dist-info/METADATA")
        wheel.writestr(info, f"Name: {name}\nVersion: {version}\n")


def _sdist(path: Path, version: str, name: str = "omninode-onex") -> None:
    data = f"Name: {name}\nVersion: {version}\n".encode()
    member = tarfile.TarInfo(f"omninode_onex-{version}/PKG-INFO")
    member.size = len(data)
    with tarfile.open(path, "w:gz") as sdist:
        sdist.addfile(member, io.BytesIO(data))


def _candidate(dist: Path, version: str) -> None:
    dist.mkdir(parents=True, exist_ok=True)
    _wheel(dist / f"omninode_onex-{version}-py3-none-any.whl", version)
    _sdist(dist / f"omninode_onex-{version}.tar.gz", version)


class Attempted:
    """What one faked install observed; a test edits it per attempt."""

    def __init__(self, interpreter: str, installer: str, role: str) -> None:
        self.interpreter = interpreter
        self.installer = installer
        self.role = role
        self.exit_code = 0
        self.log = FETCHED
        self.pip_version = CONFIG.pip_version
        self.python_full_version = f"{interpreter}.10"
        self.sys_platform = "linux"
        self.version: str | None = None
        self.url: str | None = None
        self.sha256: str | None = None
        self.raw_report: str | None = None
        self.no_report = False

    def public_release(self, version: str) -> None:
        self.version = version
        self.url = f"{CONFIG.files_origin}p/omninode_onex-{version}-py3-none-any.whl"
        self.sha256 = "0" * 64


Edit = Callable[[Attempted], None]


class FakeRuntime:
    def __init__(
        self,
        *,
        edit: Edit | None = None,
        version: str = "0.0.8",
        pipx_version: str = CONFIG.pipx_version,
        fail: str = "",
        status: int | None = 404,
        body: str = "",
        host: tuple[str, str] = ("linux", "x86_64"),
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.edit = edit
        self.version = version
        self.pipx_version = pipx_version
        self.fail = fail
        self.answer = (status, body)
        self._host = host
        self.env = dict(env or {"PATH": "/usr/bin"})
        self.calls: list[tuple[str, ...]] = []
        self.installs: list[tuple[tuple[str, ...], dict[str, str]]] = []
        self.candidate_listing: list[list[str]] = []
        self.fetched: list[str] = []

    def host(self) -> tuple[str, str]:
        return self._host

    def environment(self) -> Mapping[str, str]:
        return self.env

    def fetch(self, url: str, *, timeout: int) -> tuple[int | None, str]:
        self.fetched.append(url)
        return self.answer

    def run(
        self,
        argv: Sequence[str],
        *,
        env: Mapping[str, str],
        cwd: Path | None = None,
        timeout: int,
    ) -> ProcessResult:
        argv = tuple(argv)
        self.calls.append(argv)
        ok = ProcessResult(0, "", "")
        if self.fail and self.fail in " ".join(argv):
            return ProcessResult(1, "", "boom")
        if argv[0] == "git":
            return self._git(argv)
        if argv[:2] == ("uv", "build"):
            pyproject = Path(argv[-1]) / "pyproject.toml"
            version = pyproject.read_text("utf-8").split('version = "')[1]
            _candidate(Path(argv[3]), version.split('"')[0])
            return ok
        if argv[:3] == ("uv", "python", "find"):
            return ProcessResult(0, f"/py/{argv[-1]}/python\n", "")
        if "--report" in " ".join(argv):
            return self._install(argv, env)
        if argv[1:] == ("--version",):
            return ProcessResult(0, self.pipx_version + "\n", "")
        if argv[1:] == ("-m", "pip", "--version"):
            return ProcessResult(0, f"pip {CONFIG.pip_version} from x\n", "")
        return ok

    def _git(self, argv: tuple[str, ...]) -> ProcessResult:
        verb = argv[3]
        if verb == "rev-parse":
            return ProcessResult(0, argv[-1].removesuffix("^{commit}"), "")
        if verb == "archive":
            out = Path(argv[5].removeprefix("--output="))
            data = f'[project]\nversion = "{self.version}"\n'.encode()
            member = tarfile.TarInfo(f"{CONFIG.package_dir}/pyproject.toml")
            member.size = len(data)
            with tarfile.open(out, "w") as tar:
                tar.addfile(member, io.BytesIO(data))
        return ProcessResult(0, "", "")

    def _install(self, argv: tuple[str, ...], env: Mapping[str, str]) -> ProcessResult:
        self.installs.append((argv, dict(env)))
        words = " ".join(argv).replace("--pip-args=", "").split()
        report_path = Path(words[words.index("--report") + 1])
        candidates = Path(words[words.index("--find-links") + 1])
        self.candidate_listing.append(sorted(p.name for p in candidates.iterdir()))
        interpreter, installer = report_path.parts[-3][2:].split("-")
        seen = Attempted(interpreter, installer, report_path.parts[-2])
        if self.edit:
            self.edit(seen)
        if seen.no_report:
            return ProcessResult(seen.exit_code, seen.log, "no solution")
        wheel = next(candidates.glob("*.whl"))
        data = json.loads(json.dumps(RECORDED))
        data["pip_version"] = seen.pip_version
        data["environment"].update(
            python_full_version=seen.python_full_version,
            sys_platform=seen.sys_platform,
        )
        entry = data["install"][0]
        entry["metadata"]["version"] = seen.version or wheel.name.split("-")[1]
        entry["download_info"] = {
            "url": seen.url or wheel.as_uri(),
            "archive_info": {
                "hashes": {
                    "sha256": seen.sha256 or _sha(wheel),
                }
            },
        }
        report_path.parent.mkdir(parents=True, exist_ok=True)
        text = seen.raw_report if seen.raw_report is not None else json.dumps(data)
        report_path.write_text(text, "utf-8")
        return ProcessResult(seen.exit_code, seen.log, "")


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _handler(runtime: FakeRuntime) -> HandlerClientInstallResolve:
    return HandlerClientInstallResolve(create_client_install_container(runtime))


def _release_request(tmp_path: Path, version: str = "0.0.8", **kw: Any) -> Any:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(f'[project]\nversion = "{version}"\n', "utf-8")
    if not (tmp_path / "dist").exists():
        _candidate(tmp_path / "dist", version)
    fields: dict[str, Any] = {
        "mode": EnumInstallMode.RELEASE,
        "repo_root": str(tmp_path),
        "home_dir": str(tmp_path / "home"),
        "tag": f"omninode-onex-v{version}",
        "pyproject_path": str(pyproject),
        "dist_dir": str(tmp_path / "dist"),
        "receipts_dir": str(tmp_path / "receipts"),
    }
    fields.update(kw)
    return ModelClientInstallRequest(**fields)


def _release(
    tmp_path: Path, **runtime: Any
) -> tuple[ModelClientInstallResult, FakeRuntime]:
    fake = FakeRuntime(**runtime)
    return _handler(fake).handle(_release_request(tmp_path)), fake


def _when(interpreter: str, installer: str, change: Edit) -> Edit:
    def edit(seen: Attempted) -> None:
        if (seen.interpreter, seen.installer) == (interpreter, installer):
            change(seen)

    return edit


# --- selection -------------------------------------------------------------


def test_local_candidate_on_every_position_passes(tmp_path: Path) -> None:
    result, fake = _release(tmp_path)
    assert (result.answer, result.exit_code) == (Answer.PASS, 0)
    assert len(result.attempts) == 4
    assert len(list((tmp_path / "receipts").glob("receipt-py*.json"))) == 4
    assert all(len(names) == 2 for names in fake.candidate_listing)


def test_older_index_release_is_wrong_selection(tmp_path: Path) -> None:
    edit = _when("3.12", "pip", lambda s: s.public_release("0.0.4"))
    result, _ = _release(tmp_path, edit=edit)
    assert (result.answer, result.exit_code) == (Answer.WRONG_SELECTION, 1)
    assert "omninode_onex-0.0.4-py3-none-any.whl" in result.detail
    assert "0" * 64 in result.detail
    assert result.attempts[0].manifest.wheel.sha256 in result.detail


def test_index_wheel_with_the_candidate_name_and_digest_passes(
    tmp_path: Path,
) -> None:
    _candidate(tmp_path / "dist", "0.0.8")
    name = "omninode_onex-0.0.8-py3-none-any.whl"

    def from_index(seen: Attempted) -> None:
        seen.url = f"{CONFIG.files_origin}p/{name}"
        seen.sha256 = _sha(tmp_path / "dist" / name)

    result, _ = _release(tmp_path, edit=from_index)
    assert result.answer is Answer.PASS


def test_another_digest_is_refused(tmp_path: Path) -> None:
    result, _ = _release(tmp_path, edit=lambda s: setattr(s, "sha256", "1" * 64))
    assert result.answer is Answer.WRONG_SELECTION


# --- per-attempt refusals ----------------------------------------------------


@pytest.mark.parametrize(
    "log",
    [UNREACHABLE, "", FETCHED + UNREACHABLE],
    ids=["could-not-fetch", "no-fetched-line", "fetched-then-failed"],
)
def test_index_unreachable(tmp_path: Path, log: str) -> None:
    result, _ = _release(tmp_path, edit=lambda s: setattr(s, "log", log))
    assert result.answer is Answer.INDEX_UNREACHABLE


def test_recorded_logs_of_both_installers_prove_the_fetch() -> None:
    pipx = (FIXTURES / "pipx-1.21.8-client-page-fetched.txt").read_text("utf-8")
    for log in (FETCHED, pipx):
        assert index_page_fetched(log, CONFIG.index_url, CONFIG.project_name)


@pytest.mark.parametrize(
    ("field", "value"),
    [("pip_version", "26.0"), ("python_full_version", "3.13.1")],
)
def test_resolver_drift(tmp_path: Path, field: str, value: str) -> None:
    edit = _when("3.12", "pip", lambda s: setattr(s, field, value))
    result, _ = _release(tmp_path, edit=edit)
    assert result.answer is Answer.RESOLVER_DRIFT


def test_other_pipx_version_is_drift_before_any_install(tmp_path: Path) -> None:
    result, fake = _release(tmp_path, pipx_version="1.20.0")
    assert result.answer is Answer.RESOLVER_DRIFT
    assert fake.installs == []


@pytest.mark.parametrize("kind", ["exit-without-report", "malformed"])
def test_install_failed_writes_all_four_receipts(tmp_path: Path, kind: str) -> None:
    def broken(seen: Attempted) -> None:
        if kind == "malformed":
            seen.raw_report = "{"
        else:
            seen.exit_code, seen.no_report = 1, True

    result, _ = _release(tmp_path, edit=broken)
    assert result.answer is Answer.INSTALL_FAILED
    assert len(list((tmp_path / "receipts").glob("receipt-py*.json"))) == 4
    pipx = [a for a in result.attempts if a.installer.value == "pipx"]
    assert all(a.pipx_version == CONFIG.pipx_version for a in pipx)
    assert all(a.pip_version == "unavailable" for a in pipx)


def test_wrong_platform_and_wrong_resolver_answers_drift(tmp_path: Path) -> None:
    def both(seen: Attempted) -> None:
        seen.sys_platform, seen.pip_version = "darwin", "26.0"

    result, _ = _release(tmp_path, edit=both)
    assert result.answer is Answer.RESOLVER_DRIFT


def test_first_failing_attempt_in_the_fixed_order_answers(tmp_path: Path) -> None:
    def mixed(seen: Attempted) -> None:
        if (seen.interpreter, seen.installer) == ("3.13", "pip"):
            seen.sys_platform = "darwin"
        if (seen.interpreter, seen.installer) == ("3.12", "pipx"):
            seen.exit_code = 1

    result, _ = _release(tmp_path, edit=mixed)
    assert result.answer is Answer.INSTALL_FAILED
    assert result.detail.startswith("install_failed:pipx:3.12")


# --- refusal order before the attempts ---------------------------------------


def test_tag_mismatch(tmp_path: Path) -> None:
    fake = FakeRuntime()
    request = _release_request(tmp_path, tag="omninode-onex-v0.0.9")
    result = _handler(fake).handle(request)
    assert result.answer is Answer.TAG_MISMATCH
    assert fake.calls == []
    assert (tmp_path / "receipts" / "run-receipt.json").is_file()


def test_non_empty_receipts_directory_is_left_unchanged(tmp_path: Path) -> None:
    (tmp_path / "receipts").mkdir()
    (tmp_path / "receipts" / "old").write_text("x", "utf-8")
    result, _ = _release(tmp_path)
    assert result.answer is Answer.RECEIPTS_DIR_NOT_EMPTY
    assert [p.name for p in (tmp_path / "receipts").iterdir()] == ["old"]


@pytest.mark.parametrize(
    ("make", "expected"),
    [
        (lambda _: None, Answer.PASS),
        (lambda d: (d / "install.sh").write_text("x"), Answer.PASS),
        (
            lambda d: _sdist(d / "omninode_onex-0.0.7.tar.gz", "0.0.7"),
            Answer.UNEXPECTED_ARTIFACT,
        ),
        (
            lambda d: (d / "omninode_onex-0.0.8.tar.gz").unlink(),
            Answer.CANDIDATE_INCOMPLETE,
        ),
        (
            lambda d: _sdist(d / "omninode_onex-0.0.8.tar.gz", "0.0.8", "other"),
            Answer.CANDIDATE_METADATA_MISMATCH,
        ),
        (
            lambda d: _wheel(d / "omninode_onex-0.0.8-py3-none-any.whl", "0.0.7"),
            Answer.CANDIDATE_METADATA_MISMATCH,
        ),
    ],
)
def test_candidate_set(
    tmp_path: Path, make: Callable[[Path], object], expected: Answer
) -> None:
    _candidate(tmp_path / "dist", "0.0.8")
    make(tmp_path / "dist")
    result, fake = _release(tmp_path)
    assert result.answer is expected
    if expected is not Answer.PASS:
        assert fake.installs == []


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"host": ("darwin", "arm64")}, Answer.PLATFORM_MISMATCH),
        ({"fail": "pip==26.3.1"}, Answer.RESOLVER_BOOTSTRAP_FAILED),
        ({"status": 500}, Answer.PYPI_LOOKUP_FAILED),
        ({"status": None}, Answer.PYPI_LOOKUP_FAILED),
    ],
)
def test_refusals_before_any_attempt(
    tmp_path: Path, kwargs: dict[str, Any], expected: Answer
) -> None:
    result, fake = _release(tmp_path, **kwargs)
    assert (result.answer, result.exit_code) == (expected, 1)
    assert result.attempts == ()
    assert fake.installs == []
    assert fake.fetched in ([], ["https://pypi.org/pypi/omninode-onex/0.0.8/json"])


# --- the rerun decision ------------------------------------------------------

MANIFEST = ModelCandidateManifest(
    wheel=ModelCandidateFile(name="w.whl", sha256="1"),
    sdist=ModelCandidateFile(name="s.tar.gz", sha256="2"),
)


def _listing(**files: str) -> str:
    names = {"wheel": "w.whl", "sdist": "s.tar.gz"}
    return json.dumps(
        {
            "urls": [
                {"filename": names[k], "digests": {"sha256": v}}
                for k, v in files.items()
            ]
        }
    )


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (404, "", None),
        (500, "", Answer.PYPI_LOOKUP_FAILED),
        (200, "nope", Answer.PYPI_LOOKUP_FAILED),
        (200, '{"urls": [{"filename": "w.whl"}]}', Answer.PYPI_LOOKUP_FAILED),
        (200, _listing(wheel="1", sdist="2"), Answer.RESUME),
        (200, _listing(wheel="1"), None),
        (200, _listing(sdist="2"), None),
        (200, _listing(wheel="9"), Answer.DIGEST_CONFLICT),
        (200, _listing(sdist="9"), Answer.DIGEST_CONFLICT),
    ],
)
def test_rerun_decision(status: int, body: str, expected: Answer | None) -> None:
    assert pypi_decision(status, body, MANIFEST) is expected


def test_resume_exits_zero_without_installing(tmp_path: Path) -> None:
    _candidate(tmp_path / "dist", "0.0.8")
    urls = [
        {"filename": p.name, "digests": {"sha256": _sha(p)}}
        for p in (tmp_path / "dist").iterdir()
    ]
    result, fake = _release(tmp_path, status=200, body=json.dumps({"urls": urls}))
    assert (result.answer, result.exit_code) == (Answer.RESUME, 0)
    assert fake.installs == []


# --- commands, environment, outputs ------------------------------------------


def test_release_commands_are_the_permitted_ones(tmp_path: Path) -> None:
    result, _ = _release(tmp_path)
    for record in result.attempts:
        command = record.command
        pipx = record.installer.value == "pipx"
        values = {
            "index_url": CONFIG.index_url,
            "candidate_dir": command[command.index("--find-links") + 1]
            if not pipx
            else command[-2].split("--find-links ")[1].split()[0],
            "report": record.report_path,
            "python": command[command.index("--python") + 1] if pipx else command[0],
            "pipx": command[0],
        }
        template = PERMITTED["release"]["install"][record.installer.value]
        assert render_command(template, values) == command


def test_inherited_configuration_is_not_seen_by_the_installers(
    tmp_path: Path,
) -> None:
    inherited = {
        "PATH": "/usr/bin",
        "PIP_CONSTRAINT": "/c",
        "PIP_EXTRA_INDEX_URL": "https://other/",
        "PIP_INDEX_URL": "https://other/",
        "PIPX_DEFAULT_PYTHON": "/p",
        "PYTHONPATH": "/x",
        "XDG_CACHE_HOME": "/cache",
    }
    _, fake = _release(tmp_path, env=inherited)
    for _, env in fake.installs:
        assert env["PIP_INDEX_URL"] == CONFIG.index_url
        assert env["PIP_CONFIG_FILE"] == "/dev/null"
        for name in (
            "PIP_CONSTRAINT",
            "PIP_EXTRA_INDEX_URL",
            "PIPX_DEFAULT_PYTHON",
            "PYTHONPATH",
            "XDG_CACHE_HOME",
        ):
            assert name not in env
    assert len({env["PIPX_HOME"] for _, env in fake.installs}) == 4


@pytest.mark.parametrize(("status", "expected"), [(404, "decision=pass\n"), (500, "")])
def test_step_output_is_written_only_on_a_pass(
    tmp_path: Path, status: int, expected: str
) -> None:
    result, _ = _release(tmp_path, status=status)
    output = tmp_path / "output"
    output.write_text("", "utf-8")
    report(result, {"GITHUB_OUTPUT": str(output)})
    assert output.read_text("utf-8") == expected


def test_runtime_arguments_of_the_release_step() -> None:
    request = build_request(
        ["--mode", "release", "--tag", "t", "--pyproject", "p", "--dist", "d",
         "--receipts", "r"],
        {},
    )  # fmt: skip
    assert (request.mode, request.receipts_dir) == (EnumInstallMode.RELEASE, "r")


# --- pull_request and replay ---------------------------------------------------


def _lab_request(tmp_path: Path, mode: str, **kw: Any) -> ModelClientInstallRequest:
    fields: dict[str, Any] = {
        "mode": EnumInstallMode(mode),
        "repo_root": str(tmp_path),
        "home_dir": str(tmp_path / "home"),
        "lab_work_unit_id": f"unit-{uuid.uuid4().hex[:6]}",
        "lab_work_sha": HEAD,
    }
    fields.update(kw)
    return ModelClientInstallRequest(**fields)


@pytest.mark.parametrize(
    ("mode", "missing"),
    [
        ("replay", "lab_work_unit_id"),
        ("pull_request", "lab_work_unit_id"),
        ("pull_request", "lab_work_sha"),
    ],
)
def test_lab_unit_missing_writes_nothing(
    tmp_path: Path, mode: str, missing: str
) -> None:
    request = _lab_request(tmp_path, mode, **{missing: ""})
    result = _handler(FakeRuntime()).handle(request)
    assert result.answer is Answer.LAB_UNIT_MISSING
    assert list(tmp_path.iterdir()) == []


def _replay(
    tmp_path: Path, version: str, edit: Edit | None = None, **runtime: Any
) -> ModelClientInstallResult:
    expected = next(r for r in CONFIG.replays if r.expected_version == version)
    request = _lab_request(
        tmp_path,
        "replay",
        source_sha=expected.source_sha,
        expected_version=version,
        index_cutoff=expected.index_cutoff,
    )
    fake = FakeRuntime(version=version, edit=edit, **runtime)
    return _handler(fake).handle(request)


def _older(seen: Attempted) -> None:
    if seen.role == "unpinned":
        seen.public_release("0.0.4")


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"fail": "merge-base"}, Answer.SOURCE_NOT_ANCESTOR),
        ({"version": "0.0.1"}, Answer.VERSION_MISMATCH),
        ({"fail": "uv build"}, Answer.CANDIDATE_BUILD_FAILED),
    ],
)
def test_replay_input_and_build_refusals(
    tmp_path: Path, kwargs: dict[str, Any], expected: Answer
) -> None:
    request = _lab_request(
        tmp_path,
        "replay",
        source_sha="b" * 40,
        expected_version="0.0.5",
        index_cutoff="2026-12-17T20:11:00Z",
    )
    fake = FakeRuntime(**{"version": "0.0.5", **kwargs})
    result = _handler(fake).handle(request)
    assert result.answer is expected
    assert (Path(result.receipts_dir) / "run-receipt.json").is_file()
    assert "replay-0.0.5-unit-" in result.receipts_dir


def test_failed_control_is_not_discoverable_and_skips_its_pair(
    tmp_path: Path,
) -> None:
    def control_fails(seen: Attempted) -> None:
        if seen.role == "control" and seen.interpreter == "3.13":
            seen.exit_code = 1
        if seen.role == "unpinned" and seen.interpreter == "3.12":
            seen.public_release("0.0.4")

    result = _replay(tmp_path, "0.0.5", control_fails)
    # 3.12 pip's unpinned failure comes before 3.13's failed control.
    assert result.answer is Answer.WRONG_SELECTION
    skipped = [a for a in result.attempts if not a.executed]
    assert len(skipped) == 2
    assert all(a.not_run_reason and a.command for a in skipped)
    only = _replay(
        tmp_path,
        "0.0.5",
        lambda s: setattr(s, "exit_code", 1) if s.role == "control" else None,
    )
    assert only.answer is Answer.CANDIDATE_NOT_DISCOVERABLE


def test_pull_request_builds_the_local_version(tmp_path: Path) -> None:
    request = _lab_request(tmp_path, "pull_request", pull_request_number=7)
    result = _handler(FakeRuntime()).handle(request)
    assert result.answer is Answer.PASS
    assert {a.effective_version for a in result.attempts} == {"0.0.8+pr7"}


# --- the archive check -------------------------------------------------------


def _complete(result: ModelClientInstallResult, version: str) -> Path:
    directory = Path(result.receipts_dir)
    assert result.run_receipt is not None
    (directory / f"completion-{version}.json").write_text(
        json.dumps(
            {
                "work_unit_id": result.run_receipt.lab_work_unit_id,
                "repo": CONFIG.repository,
                "commit_sha": HEAD,
                "status": "completed",
                "exit_code": result.exit_code,
            }
        ),
        "utf-8",
    )
    return directory


def _archive(tmp_path: Path) -> list[Path]:
    old = _replay(tmp_path, "0.0.5", _older)
    new = _replay(tmp_path, "0.0.6")
    assert (old.answer, new.answer) == (Answer.WRONG_SELECTION, Answer.PASS)
    return [_complete(old, "0.0.5"), _complete(new, "0.0.6")]


def _check(directories: list[Path]) -> list[str]:
    return check_replay_archive(
        directories, head_sha=HEAD, permitted=PERMITTED["replay"], config=CONFIG
    )


def _json_edit(path: Path, change: Callable[[Any], object]) -> None:
    data = json.loads(path.read_text("utf-8"))
    change(data)
    path.write_text(json.dumps(data), "utf-8")


def test_archive_check_accepts_both_replays(tmp_path: Path) -> None:
    assert _check(_archive(tmp_path)) == []


ARCHIVE_DEFECTS: dict[str, tuple[int, str, Callable[[Any], object]]] = {
    "answer-reversed": (0, "run-receipt.json", lambda d: d.update(answer="pass")),
    "completion-exit": (0, "completion-0.0.5.json", lambda d: d.update(exit_code=0)),
    "other-unit": (1, "completion-0.0.6.json", lambda d: d.update(work_unit_id="z")),
    "other-sha": (1, "completion-0.0.6.json", lambda d: d.update(commit_sha="f" * 40)),
    "other-repo": (
        1,
        "completion-0.0.6.json",
        lambda d: d.update(repo="another-owner/omnimarket"),
    ),
    "other-source": (0, "run-receipt.json", lambda d: d.update(source_sha="c" * 40)),
    "sdist-digest": (
        0,
        "run-receipt.json",
        lambda d: d["manifest"]["sdist"].update(sha256="9"),
    ),
    "missing-record": (0, "receipt-py3.12-pip.json", lambda d: d.pop()),
    "duplicate-record": (0, "receipt-py3.12-pip.json", lambda d: d.append(d[0])),
    "installer-exit": (
        1,
        "receipt-py3.12-pip.json",
        lambda d: d[0].update(exit_code=1),
    ),
    "added-constraint": (
        1,
        "receipt-py3.12-pip.json",
        lambda d: d[1]["command"].insert(-1, "--constraint=c"),
    ),
    "pinned-unpinned": (
        1,
        "receipt-py3.13-pip.json",
        lambda d: d[1]["command"].__setitem__(-1, "omninode-onex==0.0.6"),
    ),
    "no-cutoff": (
        1,
        "receipt-py3.12-pipx.json",
        lambda d: d[1].update(index_cutoff=""),
    ),
    "shared-report-path": (
        1,
        "receipt-py3.12-pip.json",
        lambda d: d[1].update(report_path=d[0]["report_path"]),
    ),
    "altered-log": (
        1,
        "receipt-py3.12-pip.json",
        lambda d: d[0].update(log_sha256="0"),
    ),
    "pipx-backend": (
        1,
        "receipt-py3.12-pipx.json",
        lambda d: d[0].update(backend="uv"),
    ),
}


@pytest.mark.parametrize("defect", sorted(ARCHIVE_DEFECTS))
def test_archive_check_rejects(tmp_path: Path, defect: str) -> None:
    directories = _archive(tmp_path)
    index, name, change = ARCHIVE_DEFECTS[defect]
    _json_edit(directories[index] / name, change)
    assert _check(directories)


def test_archive_check_rejects_a_missing_log_and_a_shared_unit(
    tmp_path: Path,
) -> None:
    directories = _archive(tmp_path)
    assert _check([directories[0], directories[0]])
    (directories[1] / "py3.12-pip" / "control" / "installer.log").unlink()
    assert _check(directories)


def test_archive_check_of_a_pull_request_run(tmp_path: Path) -> None:
    request = _lab_request(tmp_path, "pull_request", pull_request_number=7)
    result = _handler(FakeRuntime()).handle(request)
    directory = _complete(result, "0.0.8+pr7")

    def check(number: int = 7) -> list[str]:
        return check_pull_request_archive(
            directory,
            head_sha=HEAD,
            pull_request_number=number,
            public_version="0.0.8",
            permitted=PERMITTED["pull_request"],
            config=CONFIG,
        )

    assert check() == []
    assert check(8)
    shutil.rmtree(directory / "py3.13-pipx")
    assert check()
