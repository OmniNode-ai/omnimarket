# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local undeclared-read-check hook reads the settings export CI reads, when the checkout holds one (OMN-28096).

The CI job judges with --register-file over the downloaded export; the hook read only the overlay file register, so a
build argument the store already declares was refused locally. The real hook entry is taken from .pre-commit-config.yaml
and run in a scratch repository. With an export present it alone is the register, so a stale one is INDETERMINATE and
never falls back to the file register; with none the hook reads the overlay roots as before.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit

BUILD_ARG = "ONEX_EXPORT_DECLARED"
FILE_CONTENT = 'FROM x\nARG ONEX_EXPORT_DECLARED=""\n'
REGISTER_ENTRY = (
    f"OmniNode-ai/omnimarket:Dockerfile.runtime {BUILD_ARG}=@build_context_commit"
)

FILE_REGISTER = {
    "schema_version": 1,
    "declared_build_args": [REGISTER_ENTRY],
}

EMPTY_REGISTER = {
    "schema_version": 1,
    "declared_build_args": [],
}


def _sha(document: dict[str, object]) -> str:
    return hashlib.sha256(
        json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _read_hook_entry() -> str:
    config_path = Path(__file__).resolve().parent.parent / ".pre-commit-config.yaml"
    with open(config_path) as fh:
        config = yaml.safe_load(fh)
    for repo in config["repos"]:
        for hook in repo.get("hooks", []):
            if hook["id"] == "undeclared-read-check":
                return hook["entry"]
    raise RuntimeError(
        "hook id 'undeclared-read-check' not found in .pre-commit-config.yaml"
    )


def _write_uv_stub(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    uv_path = bin_dir / "uv"
    uv_path.write_text(
        f"#!{sys.executable}\n"
        "import sys, os\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['run', 'python']:\n"
        "    args = args[2:]\n"
        "os.execv(sys.executable, [sys.executable] + args)\n"
    )
    uv_path.chmod(0o755)
    return bin_dir


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=test@example.com", "-c", "user.name=Test", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    (repo / "README.md").write_text("init\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init", "--no-gpg-sign")
    return repo


def _stage_dockerfile(repo: Path) -> None:
    (repo / "Dockerfile.runtime").write_text(FILE_CONTENT)
    _git(repo, "add", "Dockerfile.runtime")


def _write_roots(tmp_path: Path, register: dict[str, object]) -> Path:
    roots = tmp_path / "roots"
    (roots / "declared_settings").mkdir(parents=True, exist_ok=True)
    (roots / "declared_settings" / "overlay.yaml").write_text(yaml.safe_dump(register))
    return roots


def _write_export(
    repo: Path,
    *,
    document: dict[str, object],
    age: timedelta = timedelta(minutes=5),
    exported_at: str | None = None,
    sha: str | None = None,
) -> Path:
    export_dir = repo / ".declared-settings-export"
    export_dir.mkdir(parents=True, exist_ok=True)
    body = {
        "overlay_id": "declared_settings",
        "exported_at": exported_at
        if exported_at is not None
        else (datetime.now(UTC) - age).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sha256": sha if sha is not None else _sha(document),
        "document": document,
    }
    path = export_dir / "declared_settings.export.json"
    path.write_text(json.dumps(body))
    return path


def _run_hook(tmp_path: Path, repo: Path, roots: Path) -> int:
    entry = _read_hook_entry()
    argv = shlex.split(entry)
    bin_dir = _write_uv_stub(tmp_path)
    env = scrub_git_location_env(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env['PATH']}"
    env["ONEX_SKILL_OVERLAY_ROOTS"] = str(roots)
    result = subprocess.run(
        argv,
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    return result.returncode


@pytest.mark.parametrize(
    ("export", "export_age_hours", "file_register", "expected"),
    [
        (FILE_REGISTER, 0, EMPTY_REGISTER, 0),
        (EMPTY_REGISTER, 0, FILE_REGISTER, 1),
        (EMPTY_REGISTER, 25, FILE_REGISTER, 3),
        (None, 0, FILE_REGISTER, 0),
        (None, 0, EMPTY_REGISTER, 1),
    ],
    ids=[
        "export-declares",
        "export-refuses",
        "stale-export-never-falls-back",
        "no-export-file-declares",
        "no-export-file-refuses",
    ],
)
def test_hook_register(
    tmp_path: Path,
    export: dict[str, object] | None,
    export_age_hours: int,
    file_register: dict[str, object],
    expected: int,
) -> None:
    repo = _init_git_repo(tmp_path)
    _stage_dockerfile(repo)
    if export is not None:
        _write_export(repo, document=export, age=timedelta(hours=export_age_hours))
    roots = _write_roots(tmp_path, file_register)
    assert _run_hook(tmp_path, repo, roots) == expected
