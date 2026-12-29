# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Opt-in GitHub proof and CLI invocation from a directory outside omnimarket."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validation.validator_dev_tag_lineage import ValidatorDevTagLineage
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_dev_tag_lineage_effect.handlers.handler_dev_tag_lineage import (
    HandlerDevTagLineage,
)

pytestmark = [pytest.mark.integration, pytest.mark.timeout(240)]

_URL = "https://github.com/OmniNode-ai/omnibase_core.git"
_REAL = "dev-20261029143607-342000ec5702"
_MISSING = "dev-20261029143607-000000000000"
_IDENTITY_RULES = ",".join(
    rule.rule_id
    for rule in ValidatorDevTagLineage().contract.rules
    if (rule.parameters or {})["phase"] == "identity"
)


def _source(
    tag: str, spec: str = ">=0.47.58,<0.48.0", override: str | None = None
) -> str:
    text = f'[project]\nname = "consumer"\nversion = "1.0.0"\ndependencies = ["omnibase-core{spec}"]\n[tool.uv.sources]\nomnibase-core = {{git = "{_URL}", tag = "{tag}"}}\n'

    if override is not None:
        text += f'\n[tool.uv]\noverride-dependencies = ["omnibase-core{override}"]\n'
    return text


# The cases share one install, so the limits are per step and fit the per-test limit
# above, which also covers the fixture for the first case. Measured: a case that
# installed for itself took 18 to 38 s on a loaded lab host and 22 s with an empty uv
# cache; the hosted record for this file was 139 s for seven such cases.
_INSTALL_LIMIT_S = 150
_COMMAND_LIMIT_S = 60


def _outside_env() -> dict[str, str]:
    """The environment of a consumer that knows nothing about this checkout."""
    env = scrub_git_location_env()
    for key in (
        "PYTHONPATH",
        "PYTHONHOME",
        "VIRTUAL_ENV",
        "UV_PROJECT_ENVIRONMENT",
        "UV_PYTHON",
    ):
        env.pop(key, None)
    worktree = Path(__file__).resolve().parents[4]
    env["PATH"] = os.pathsep.join(
        location
        for location in env["PATH"].split(os.pathsep)
        if location
        and not Path(location).resolve().is_relative_to(worktree)
        and not {".venv", "venv", "builds-v0"}.intersection(Path(location).parts)
    )
    return env


def _install_consumer(root: Path) -> Path:
    """Install this checkout into a new environment, as a consumer does.

    The dependencies resolve from the package's own declarations, not from this
    repository's lock. The caller's uv cache is kept, so only what it does not hold is
    downloaded, and uv retries a download that goes silent for 30 s whatever the
    calling job allows.
    """
    python = root / "venv" / "bin" / "python"
    worktree = Path(__file__).resolve().parents[4]
    env = _outside_env()
    env["UV_HTTP_TIMEOUT"] = "30"
    for command in (
        ["uv", "venv", "--python", sys.executable, str(root / "venv")],
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            "--refresh-package",
            "omnimarket",
            f"omnimarket @ {worktree.as_uri()}",
        ],
    ):
        result = subprocess.run(
            command,
            cwd=root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
            timeout=_INSTALL_LIMIT_S,
        )
        assert result.returncode == 0, result.stdout + result.stderr
    return python


@pytest.fixture(scope="module")
def consumer_python(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One install for every command line case in this module."""
    return _install_consumer(tmp_path_factory.mktemp("consumer"))


@pytest.mark.parametrize(("tag", "expected"), [(_REAL, []), (_MISSING, ["tag_absent"])])
def test_github_tag_identity(tmp_path: Path, tag: str, expected: list[str]) -> None:
    (tmp_path / "pyproject.toml").write_text(_source(tag))
    result = ValidatorDevTagLineage(
        root=tmp_path, resolver=HandlerDevTagLineage().handle
    ).validate(tmp_path)
    assert [issue.rule_name for issue in result.issues] == expected


@pytest.mark.parametrize(
    ("tag", "spec", "override", "source_kind", "rules", "exit_code", "rule"),
    [
        (_REAL, ">=0.47.58,<0.48.0", None, "tag", None, 0, None),
        (
            _REAL,
            ">=0.47.58,<0.48.0",
            "==0.47.58",
            "tag",
            None,
            1,
            "first_party_version_override",
        ),
        (_REAL, ">=0.47.58,<0.48.0", "==0.47.58", "tag", _IDENTITY_RULES, 0, None),
        (_MISSING, ">=0.47.58,<0.48.0", None, "tag", None, 1, "tag_absent"),
        (_REAL, ">=0.47.58,<0.48.0", None, "rev", None, 1, "first_party_not_dev_tag"),
        (
            _REAL,
            ">=0.47.58,<0.48.0",
            None,
            "release",
            None,
            1,
            "first_party_release_only",
        ),
        (_REAL, ">=0.48.0,<0.49.0", None, "tag", None, 1, "declared_version_mismatch"),
    ],
)
def test_cli_from_external_directory(
    tmp_path: Path,
    consumer_python: Path,
    tag: str,
    spec: str,
    override: str | None,
    source_kind: str,
    rules: str | None,
    exit_code: int,
    rule: str | None,
) -> None:
    text = _source(tag, spec, override)
    if source_kind == "rev":
        text = text.replace(f'tag = "{tag}"', f'rev = "{"a" * 40}"')
    elif source_kind == "release":
        text = text[: text.index("[tool.uv.sources]")]
    (tmp_path / "pyproject.toml").write_text(text)
    result = subprocess.run(
        [
            str(consumer_python),
            "-m",
            "omnimarket.nodes.node_dev_tag_lineage_effect.runtime_dev_tag_lineage",
            "pyproject.toml",
            "--package",
            "omnibase-core",
            *(["--rules", rules] if rules is not None else []),
        ],
        cwd=tmp_path,
        env=_outside_env(),
        text=True,
        capture_output=True,
        check=False,
        timeout=_COMMAND_LIMIT_S,
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    if rule is not None:
        assert rule in result.stdout


def _record_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[list[str], dict[str, str]]]:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs["env"]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


def test_cli_install_reuses_the_runner_uv_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner_cache = str(tmp_path / "runner-cache")
    monkeypatch.setenv("UV_CACHE_DIR", runner_cache)
    calls = _record_runs(monkeypatch)
    _install_consumer(tmp_path)
    _, (install, env) = calls
    assert env["UV_CACHE_DIR"] == runner_cache
    assert env["UV_HTTP_TIMEOUT"] == "30"
    assert install[install.index("--refresh-package") + 1] == "omnimarket"


def test_cli_case_runs_the_installed_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python = tmp_path / "installed" / "python"
    calls = _record_runs(monkeypatch)
    test_cli_from_external_directory(
        tmp_path, python, _REAL, ">=0.47.58,<0.48.0", None, "tag", None, 0, None
    )
    ((argv, _),) = calls
    assert argv[:2] == [str(python), "-m"]
