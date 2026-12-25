# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Actual-Git boundary tests for the immutable OMN-17851 pre-push bootstrap."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.hooks import install_prepush_hook as installer

pytestmark = pytest.mark.unit


def _run(*args: str, cwd: Path, **kwargs: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args, cwd=cwd, check=False, capture_output=True, text=True, **kwargs
    )


def _git(repo: Path, *args: str) -> str:
    result = _run("git", *args, cwd=repo)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _write_fixture_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / ".pre-commit-config.yaml").write_text(
        "repos:\n"
        "  - repo: local\n"
        "    hooks:\n"
        "      - id: committed-content-check\n"
        "        name: committed content check\n"
        "        entry: bash validate.sh\n"
        "        language: system\n"
        "        pass_filenames: false\n"
        "        always_run: true\n"
        "        stages: [pre-push]\n",
        encoding="utf-8",
    )
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (repo / "subject.py").write_text("state = 'base'\n", encoding="utf-8")
    (repo / "validate.sh").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'printf \'%s|%s\\n\' "$PWD" "$(cat subject.py)" > "$PREPUSH_RECORD"\n'
        "if grep -q bad subject.py; then exit 19; fi\n",
        encoding="utf-8",
    )
    (repo / "validate.sh").chmod(0o755)
    _commit(repo, "base")
    return repo


def _prepared_cache(repo: Path, sha: str, cache_root: Path) -> Path:
    entry = cache_root / sha
    tree = entry / "tree"
    venv_python = entry / "venv" / "bin" / "python"
    tree.parent.mkdir(parents=True)
    _git(repo, "worktree", "add", "--detach", str(tree), sha)
    venv_python.parent.mkdir(parents=True)
    venv_python.symlink_to(Path(sys.executable))
    (entry / "manifest.json").write_text(
        json.dumps(
            installer._manifest_data(tree=tree, local_sha=sha, venv=entry / "venv")
        )
        + "\n",
        encoding="utf-8",
    )
    return entry


def _run_bootstrap(
    hook: Path, repo: Path, refs: str, cache_root: Path, record: Path
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PATH"] = f"{Path(sys.executable).parent}{os.pathsep}{env.get('PATH', '')}"
    env["PREPUSH_SNAPSHOT_CACHE_ROOT"] = str(cache_root)
    env["PREPUSH_RECORD"] = str(record)
    env["PYTHONPATH"] = "/must-not-leak"
    env["VIRTUAL_ENV"] = "/must-not-leak"
    return subprocess.run(
        [str(hook), "origin", "https://example.invalid/repo.git"],
        cwd=repo,
        input=refs,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


def _install(repo: Path) -> Path:
    return installer.install(cwd=repo)


def test_precommit_python_preserves_virtualenv_launcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launcher = Path(sys.executable)
    assert launcher.is_symlink()
    monkeypatch.setattr(installer.shutil, "which", lambda _name: None)

    assert installer._precommit_python() == str(launcher)


def test_bootstrap_preserves_precommit_launcher_before_global_python() -> None:
    """The installed hook must not overwrite a venv pre-commit launcher.

    h105 has an older ambient Homebrew ``pre_commit`` than the project venv.
    If the bootstrap finds the venv launcher and then still probes global
    Python candidates, prepared-manifest validation compares two different
    pre-commit versions and fails before running the target hook.
    """
    bootstrap = installer.BOOTSTRAP
    precommit_assignment = bootstrap.index('precommit_python="$candidate"')
    fallback_guard = bootstrap.index('if [[ -z "$precommit_python" ]]; then')
    fallback_loop = bootstrap.index(
        "for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 python3;"
    )

    assert precommit_assignment < fallback_guard < fallback_loop


def _versioned_interpreter(path: Path, version: str) -> Path:
    """An interpreter that reports ``version`` as its pre-commit and otherwise
    behaves as the test interpreter."""
    path.write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        f'  *"constants import VERSION"*) echo "{version}";;\n'
        '  "-c import pre_commit") exit 0;;\n'
        f'  *) exec "{sys.executable}" "$@";;\n'
        "esac\n",
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


def test_hook_resolves_the_precommit_interpreter_the_manifest_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preparation and the hook must read pre-commit's version from one interpreter.

    ``--prepare`` run through ``uv run`` resolves the locked pre-commit (here
    4.5.1) while the hook, run by a plain ``git push``, resolves the first
    ``pre-commit`` on PATH (here 4.6.1). Both versions are compared as the
    manifest check requires; the hook must use the interpreter the manifest names.
    """
    repo = _write_fixture_repo(tmp_path)
    sha = _git(repo, "rev-parse", "HEAD")
    locked = _versioned_interpreter(tmp_path / "locked-python", "4.5.1")
    ambient = _versioned_interpreter(tmp_path / "ambient-python", "4.6.1")
    monkeypatch.setattr(installer, "_precommit_python", lambda: str(locked))
    cache_root = tmp_path / "cache"
    _prepared_cache(repo, sha, cache_root)
    manifest = json.loads((cache_root / sha / "manifest.json").read_text("utf-8"))
    assert manifest["pre_commit_version"] == "4.5.1"
    hook = _install(repo)
    bin_dir = tmp_path / "ambient-bin"
    bin_dir.mkdir()
    launcher = bin_dir / "pre-commit"
    launcher.write_text(f"#!{ambient}\n", encoding="utf-8")
    launcher.chmod(0o755)
    record = tmp_path / "record.txt"
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["PREPUSH_SNAPSHOT_CACHE_ROOT"] = str(cache_root)
    env["PREPUSH_RECORD"] = str(record)

    result = subprocess.run(
        [str(hook), "origin", "https://example.invalid/repo.git"],
        cwd=repo,
        input=f"refs/heads/topic {sha} refs/heads/topic {'0' * 40}\n",
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    assert "does not match committed target" not in result.stderr, result.stderr
    assert result.returncode == 0, result.stderr
    assert record.exists(), f"{result.stdout}\n{result.stderr}"


def test_committed_sha_is_checked_when_staged_and_unstaged_edits_mask_it(
    tmp_path: Path,
) -> None:
    repo = _write_fixture_repo(tmp_path)
    bad_sha: str
    (repo / "subject.py").write_text("state = 'bad'\n", encoding="utf-8")
    bad_sha = _commit(repo, "committed bad")
    cache_root = tmp_path / "cache"
    _prepared_cache(repo, bad_sha, cache_root)
    hook = _install(repo)

    # Deliberate concurrent author mutation after local_sha was chosen.
    (repo / "subject.py").write_text("state = 'good staged'\n", encoding="utf-8")
    _git(repo, "add", "subject.py")
    (repo / "subject.py").write_text("state = 'good unstaged'\n", encoding="utf-8")
    before = (
        _git(repo, "diff", "--binary"),
        _git(repo, "diff", "--cached", "--binary"),
        _git(repo, "status", "--porcelain=v1"),
    )
    record = tmp_path / "record.txt"
    result = _run_bootstrap(
        hook,
        repo,
        f"refs/heads/topic {bad_sha} refs/heads/topic {'0' * 40}\n",
        cache_root,
        record,
    )

    assert result.returncode == 1, result.stderr
    assert "committed-content-check" in result.stdout
    assert record.exists(), f"{result.stdout}\n{result.stderr}"
    assert "state = 'bad'" in record.read_text(encoding="utf-8")
    after = (
        _git(repo, "diff", "--binary"),
        _git(repo, "diff", "--cached", "--binary"),
        _git(repo, "status", "--porcelain=v1"),
    )
    assert after == before
    assert not list(tmp_path.glob("onex-prepush-snapshot.*"))


def test_no_selected_ref_is_a_noop_without_all_files_fallback(tmp_path: Path) -> None:
    repo = _write_fixture_repo(tmp_path)
    hook = _install(repo)
    record = tmp_path / "record.txt"

    result = _run_bootstrap(
        hook,
        repo,
        f"refs/heads/deleted {'0' * 40} refs/heads/deleted {'0' * 40}\n",
        tmp_path / "missing-cache",
        record,
    )

    assert result.returncode == 0, result.stderr
    assert not record.exists()


def test_missing_prepared_target_fails_closed_without_mutating_caller(
    tmp_path: Path,
) -> None:
    repo = _write_fixture_repo(tmp_path)
    sha = _git(repo, "rev-parse", "HEAD")
    (repo / "subject.py").write_text("uncommitted\n", encoding="utf-8")
    before = _git(repo, "diff", "--binary")
    hook = _install(repo)

    result = _run_bootstrap(
        hook,
        repo,
        f"refs/heads/topic {sha} refs/heads/topic {'0' * 40}\n",
        tmp_path / "missing-cache",
        tmp_path / "record.txt",
    )

    assert result.returncode == 1
    assert "prepared target environment unavailable" in result.stderr
    assert _git(repo, "diff", "--binary") == before


@pytest.mark.parametrize("leading_ref", [True, False])
def test_precommit_parser_selects_later_ref_and_root_all_files(
    tmp_path: Path, leading_ref: bool
) -> None:
    repo = _write_fixture_repo(tmp_path)
    sha = _git(repo, "rev-parse", "HEAD")
    cache_root = tmp_path / "cache"
    _prepared_cache(repo, sha, cache_root)
    hook = _install(repo)
    record = tmp_path / "record.txt"
    refs = (
        f"refs/heads/delete {'0' * 40} refs/heads/delete {'0' * 40}\n"
        f"refs/heads/topic {sha} refs/heads/topic {'0' * 40}\n"
        if leading_ref
        else f"refs/heads/topic {sha} refs/heads/topic {'0' * 40}\n"
    )

    result = _run_bootstrap(hook, repo, refs, cache_root, record)

    assert result.returncode == 0, result.stderr
    assert "state = 'base'" in record.read_text(encoding="utf-8")


def test_corrupt_manifest_fails_closed_without_mutating_caller(tmp_path: Path) -> None:
    repo = _write_fixture_repo(tmp_path)
    sha = _git(repo, "rev-parse", "HEAD")
    cache_root = tmp_path / "cache"
    entry = _prepared_cache(repo, sha, cache_root)
    (entry / "manifest.json").write_text(
        json.dumps({"sha": "0" * 40, "lock_sha256": "0" * 64}) + "\n",
        encoding="utf-8",
    )
    (repo / "subject.py").write_text("author edit\n", encoding="utf-8")
    before = _git(repo, "diff", "--binary")
    hook = _install(repo)

    result = _run_bootstrap(
        hook,
        repo,
        f"refs/heads/topic {sha} refs/heads/topic {'0' * 40}\n",
        cache_root,
        tmp_path / "record.txt",
    )

    assert result.returncode == 1
    assert (
        "prepared environment identity does not match committed target" in result.stderr
    )
    assert _git(repo, "diff", "--binary") == before


def test_prepare_reports_a_corrupt_existing_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _write_fixture_repo(tmp_path)
    sha = _git(repo, "rev-parse", "HEAD")
    cache_root = tmp_path / "cache"
    entry = _prepared_cache(repo, sha, cache_root)
    (entry / "manifest.json").write_text("{not-json", encoding="utf-8")
    monkeypatch.setenv("PREPUSH_SNAPSHOT_CACHE_ROOT", str(cache_root))

    with pytest.raises(
        installer.HookInstallError, match="cannot read prepared cache manifest"
    ):
        installer.prepare(cwd=repo, local_sha=sha)


_STALE_ADAPTER = (
    Path(__file__).parent / "fixtures" / "prepush_snapshot_adapter_e1f1769136.txt"
)


def test_stale_adapter_is_replaced_by_the_current_one(tmp_path: Path) -> None:
    """The adapter text e1f1769136 installed (recorded) is replaced, not refused."""
    repo = _write_fixture_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    adapter = hooks / installer.ADAPTER_NAME
    adapter.write_text(_STALE_ADAPTER.read_text(encoding="utf-8"), encoding="utf-8")
    assert adapter.read_bytes() != installer.ADAPTER_SOURCE.read_bytes()

    _install(repo)

    assert adapter.read_bytes() == installer.ADAPTER_SOURCE.read_bytes()
    assert installer.check_installation(cwd=repo)[0]


def test_unknown_adapter_is_still_refused(tmp_path: Path) -> None:
    repo = _write_fixture_repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    adapter = hooks / installer.ADAPTER_NAME
    adapter.write_text("#!/bin/sh\necho someone else's hook\n", encoding="utf-8")

    with pytest.raises(installer.HookInstallError, match="unknown snapshot adapter"):
        _install(repo)

    assert "someone else" in adapter.read_text(encoding="utf-8")


_LANDING_WRAPPER = (
    "#!/usr/bin/env bash\n"
    "# OMN-26868: pre-push file range = the PR's own diff "
    "(merge-base with the base branch to the pushed commit)\n"
)


def _repo_with_hook(tmp_path: Path, text: str) -> Path:
    repo = _write_fixture_repo(tmp_path)
    hook = repo / ".git" / "hooks" / "pre-push"
    hook.write_text(text, encoding="utf-8")
    hook.chmod(0o755)
    return repo


def _bin_dir(tmp_path: Path, *, uv: Path | None = None) -> Path:
    """A PATH holding git and, when given, a uv shim; never the real uv."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "git").symlink_to(shutil.which("git") or "git")
    if uv is not None:
        shim = bin_dir / "uv"
        shim.write_text(f'#!/bin/sh\necho "$@" >> {uv}\nexit 0\n', encoding="utf-8")
        shim.chmod(0o755)
    return bin_dir


def _prepare_as_script(
    path_dir: Path, repo: Path, tmp_path: Path
) -> subprocess.CompletedProcess[str]:
    """Run --prepare as a script under an interpreter that cannot import omnimarket."""
    return subprocess.run(
        [sys.executable, "-I", "-S", installer.__file__, "--prepare", "abc123"],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo,
        env={"PATH": str(path_dir), "HOME": str(tmp_path / "home")},
    )


def test_prepare_reexecs_under_uv(tmp_path: Path) -> None:
    repo = _repo_with_hook(tmp_path, f"#!/bin/sh\n# {installer.BOOTSTRAP_MARKER}\n")
    calls = tmp_path / "calls.txt"

    result = _prepare_as_script(_bin_dir(tmp_path, uv=calls), repo, tmp_path)

    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8") == (
        f"run --frozen python {installer.__file__} --prepare abc123\n"
    )


def test_prepare_without_uv_refuses(tmp_path: Path) -> None:
    repo = _repo_with_hook(tmp_path, f"#!/bin/sh\n# {installer.BOOTSTRAP_MARKER}\n")

    result = _prepare_as_script(_bin_dir(tmp_path), repo, tmp_path)

    assert result.returncode == 1
    assert "uv" in result.stderr
    assert "Traceback" not in result.stderr


def test_prepare_skips_without_bootstrap(tmp_path: Path) -> None:
    repo = _repo_with_hook(tmp_path, _LANDING_WRAPPER)

    result = _prepare_as_script(_bin_dir(tmp_path), repo, tmp_path)

    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("skipped:")
    assert result.stdout.count("\n") == 1
    assert not (tmp_path / "home").exists()


def test_prepare_runs_with_bootstrap(tmp_path: Path) -> None:
    repo = _repo_with_hook(tmp_path, f"#!/bin/sh\n# {installer.BOOTSTRAP_MARKER}\n")
    calls = tmp_path / "calls.txt"

    result = _prepare_as_script(_bin_dir(tmp_path, uv=calls), repo, tmp_path)

    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == [
        f"run --frozen python {installer.__file__} --prepare abc123"
    ]


def test_install_names_the_landing_wrapper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _repo_with_hook(tmp_path, _LANDING_WRAPPER)
    hook = repo / ".git" / "hooks" / "pre-push"
    before = hook.read_bytes()
    monkeypatch.chdir(repo)

    assert installer.main(["--install"]) == 1

    assert hook.read_bytes() == before
    err = capsys.readouterr().err
    assert "landing step owns" in err
    assert "nothing is to be installed or deleted" in err
