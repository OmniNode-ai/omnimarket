# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22598: the heavy-work guard reads repo, head and push hint from the directory the command runs in."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_heavy_work_guard_compute.handlers import (
    heavy_work_decision as guard,
)

_PUSH_HINT = "git" + " push"
_RETIRED_FLAG = "--via bus"
_INSTALL_PATH_PLACEHOLDER = "<installPath of omni@omninode-internal in ~/.claude/plugins/installed_plugins.json>"


@pytest.fixture(autouse=True)
def _clean_git_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove every GIT_* variable from the environment and set safe defaults."""
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(args: list[str], cwd: Path) -> str:
    """Run a git command and return stripped stdout."""
    result = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return result.stdout.strip()


def _git_commit(cwd: Path) -> None:
    """Create an empty commit with deterministic author info."""
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--allow-empty",
            "-m",
            f"init {cwd.name}",
        ],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )


def _init_clone(path: Path, origin_url: str) -> str:
    """Initialise a git repo at *path* with *origin_url* as origin and one empty commit.

    Returns the HEAD sha.
    """
    path.mkdir(parents=True, exist_ok=True)
    _git(["init"], cwd=path)
    _git(["remote", "add", "origin", origin_url], cwd=path)
    _git_commit(path)
    return _git(["rev-parse", "HEAD"], cwd=path)


def _head_sha(path: Path) -> str:
    return _git(["rev-parse", "HEAD"], cwd=path)


# ---------------------------------------------------------------------------
# 1. AC1 - classify
# ---------------------------------------------------------------------------


class TestClassifyNotHeavy:
    """Commands that are NOT the full test-suite → classify returns None."""

    @pytest.mark.parametrize(
        "command",
        [
            "pytest tests/test_x.py -q 2>&1",
            "uv run pytest tests/test_x.py > out.log",
            "uv run pytest tests/test_x.py -n 0",
            "pytest -n0 tests/test_x.py",
            "pytest tests/test_x.py::test_a",
        ],
    )
    def test_not_heavy(self, command: str) -> None:
        assert guard.classify(command) is None


class TestClassifyHeavy:
    """Commands that ARE the full test-suite → classify returns 'test-suite'."""

    @pytest.mark.parametrize(
        "command",
        [
            "pytest tests/",
            "pytest tests/a.py tests/b.py",
            "pytest tests/a.py -n 4",
            "pytest tests/a.py -nauto",
            "pytest tests/a.py -n auto",
            "pytest tests/a.py -m unit",
            "uv run python -m pytest tests/",
        ],
    )
    def test_heavy(self, command: str) -> None:
        assert guard.classify(command) == "test-suite"


# ---------------------------------------------------------------------------
# 2. AC2 - refusal text content
# ---------------------------------------------------------------------------


class TestRefusalText:
    """Refusal text must mention onex_lab_run.py and must NOT name the retired bus command."""

    def test_refusal_contains_lab_run_script(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _init_clone(repo, "https://github.com/Org/repo.git")
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "pytest tests/"},
            "cwd": str(repo),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "onex_lab_run.py" in reason
        assert _RETIRED_FLAG not in reason


class TestRefusalDefaultTransport:
    """The printed lab line uses the lab-run default transport (fetch first, push on need)."""

    @pytest.mark.parametrize("has_remote_ref", [True, False])
    def test_refusal_has_no_transport_flag(
        self, tmp_path: Path, has_remote_ref: bool
    ) -> None:
        repo = tmp_path / "repo"
        _init_clone(repo, "https://github.com/Org/repo.git")
        if has_remote_ref:
            _git(["update-ref", "refs/remotes/origin/main", "HEAD"], cwd=repo)
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "uv run pytest tests/a.py tests/b.py"},
            "cwd": str(repo),
        }
        code, reason = guard.decide(
            payload,
            load1=99.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "onex_lab_run.py" in reason
        assert "--transport" not in reason
        assert (f"{_PUSH_HINT} origin" in reason) is (not has_remote_ref)


# ---------------------------------------------------------------------------
# 3. cd-awareness
# ---------------------------------------------------------------------------


class TestCdAwareness:
    """The guard must resolve the correct repo from cd directives in the command."""

    def test_cd_to_other_repo(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        repo_b = tmp_path / "b"
        _init_clone(repo_a, "https://github.com/Org/repo_a.git")
        _init_clone(repo_b, "https://github.com/Org/repo_b.git")
        sha_a = _head_sha(repo_a)
        sha_b = _head_sha(repo_b)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": f"cd {repo_b} && uv run pytest tests/x.py tests/y.py",
            },
            "cwd": str(repo_a),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "--repo repo_b" in reason
        assert f"--sha {sha_b}" in reason
        assert "repo_a" not in reason
        assert sha_a not in reason
        # b head is on no remote ref: the push hint is present
        assert f"\n  {_PUSH_HINT}" in reason

    def test_cd_to_other_repo_after_update_ref(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        repo_b = tmp_path / "b"
        _init_clone(repo_a, "https://github.com/Org/repo_a.git")
        _init_clone(repo_b, "https://github.com/Org/repo_b.git")
        # Push b's head to a fake remote ref so it IS on a remote ref
        _git(["update-ref", "refs/remotes/origin/main", "HEAD"], cwd=repo_b)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": f"cd {repo_b} && uv run pytest tests/x.py tests/y.py",
            },
            "cwd": str(repo_a),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert _PUSH_HINT not in reason

    def test_relative_cd(self, tmp_path: Path) -> None:
        repo_b = tmp_path / "b"
        _init_clone(repo_b, "https://github.com/Org/repo_b.git")
        sha_b = _head_sha(repo_b)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": "cd b && pytest tests/",
            },
            "cwd": str(tmp_path),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "--repo repo_b" in reason
        assert f"--sha {sha_b}" in reason

    def test_cd_parent(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        repo_b = tmp_path / "b"
        _init_clone(repo_a, "https://github.com/Org/repo_a.git")
        _init_clone(repo_b, "https://github.com/Org/repo_b.git")
        sha_b = _head_sha(repo_b)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": "cd ../b && pytest tests/",
            },
            "cwd": str(repo_a),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "--repo repo_b" in reason
        assert f"--sha {sha_b}" in reason

    def test_cd_to_missing_dir_falls_back_to_cwd(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        _init_clone(repo_a, "https://github.com/Org/repo_a.git")
        sha_a = _head_sha(repo_a)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": "cd nonexistent_dir && pytest tests/",
            },
            "cwd": str(repo_a),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "--repo repo_a" in reason
        assert f"--sha {sha_a}" in reason

    def test_last_cd_wins(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        repo_b = tmp_path / "b"
        _init_clone(repo_a, "https://github.com/Org/repo_a.git")
        _init_clone(repo_b, "https://github.com/Org/repo_b.git")
        sha_a = _head_sha(repo_a)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": f"cd {repo_b}; cd ../a && pytest tests/",
            },
            "cwd": str(tmp_path),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "--repo repo_a" in reason
        assert f"--sha {sha_a}" in reason

    def test_cd_after_heavy_segment_ignored(self, tmp_path: Path) -> None:
        repo_a = tmp_path / "a"
        repo_b = tmp_path / "b"
        _init_clone(repo_a, "https://github.com/Org/repo_a.git")
        _init_clone(repo_b, "https://github.com/Org/repo_b.git")
        sha_a = _head_sha(repo_a)

        payload = {
            "tool_name": "Bash",
            "tool_input": {
                "command": f"pytest tests/ && cd {repo_b}",
            },
            "cwd": str(repo_a),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "--repo repo_a" in reason
        assert f"--sha {sha_a}" in reason

    def test_no_cd_no_cwd_uses_placeholders(self) -> None:
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "pytest tests/"},
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "<repo>" in reason
        assert "<sha>" in reason

    def test_cwd_not_a_directory_uses_placeholders(self, tmp_path: Path) -> None:
        fake_file = tmp_path / "not_a_dir"
        fake_file.write_text("hello")

        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "pytest tests/"},
            "cwd": str(fake_file),
        }
        code, reason = guard.decide(
            payload,
            load1=60.0,
            cores=24,
            bar=0.75,
            environ={},
            install_path="/fake/install",
        )
        assert code == 2
        assert "<repo>" in reason
        assert "<sha>" in reason


# ---------------------------------------------------------------------------
# 4. Purity - no forbidden calls, only stdlib imports
# ---------------------------------------------------------------------------


class TestPurity:
    """The module source must not reference os.environ, getenv, getloadavg, cpu_count,
    and every top-level import must be a stdlib module."""

    @pytest.fixture
    def source(self) -> str:
        import inspect

        return inspect.getsource(guard)

    @pytest.mark.parametrize(
        "forbidden",
        ["os.environ", "getenv", "getloadavg", "cpu_count"],
    )
    def test_no_forbidden_calls(self, source: str, forbidden: str) -> None:
        assert forbidden not in source, f"Module must not contain {forbidden!r}"

    def test_all_imports_are_stdlib(self) -> None:
        import inspect

        source = inspect.getsource(guard)
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in sys.stdlib_module_names, f"Non-stdlib import: {top}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                assert top in sys.stdlib_module_names, f"Non-stdlib import: {top}"


# ---------------------------------------------------------------------------
# 5. run_hook
# ---------------------------------------------------------------------------


def _write_plugin_file(home: Path, install_path: str) -> None:
    """Write a minimal installed_plugins.json under *home*."""
    plugins_dir = home / ".claude" / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    data = {
        "plugins": {
            "omni@omninode-internal": [
                {"installPath": install_path},
            ],
        },
    }
    (plugins_dir / "installed_plugins.json").write_text(json.dumps(data))


def _run_hook(
    stdin_text: str, environ: dict[str, str], load1: float, cores: int
) -> tuple[int, str]:
    """Read the registry text the way the hook wrapper does, then call run_hook."""
    registry = Path(environ.get("HOME", "/nonexistent")) / ".claude" / "plugins"
    try:
        text = (registry / "installed_plugins.json").read_text()
    except OSError:
        text = ""
    return guard.run_hook(stdin_text, environ, load1, cores, text)


class TestRunHook:
    """run_hook reads stdin JSON, resolves install path and bar, and decides."""

    def test_refuses_at_high_load(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        _write_plugin_file(home, "/x/omni/1.0")

        stdin_text = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
            }
        )
        environ = {"HOME": str(home)}

        code, reason = _run_hook(stdin_text, environ, load1=60.0, cores=24)
        assert code == 2
        assert "python3 /x/omni/1.0/scripts/onex_lab_run.py" in reason

    def test_allows_at_low_load(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        _write_plugin_file(home, "/x/omni/1.0")

        stdin_text = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
            }
        )
        environ = {"HOME": str(home)}

        code, reason = _run_hook(stdin_text, environ, load1=6.0, cores=24)
        assert code == 0
        assert reason == ""

    def test_bar_override_low(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        _write_plugin_file(home, "/x/omni/1.0")

        stdin_text = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
            }
        )
        environ = {
            "HOME": str(home),
            "ONEX_HEAVY_WORK_MAX_LOAD_PER_CORE": "0.1",
        }
        # 6 / 24 = 0.25 > 0.1 → should refuse
        code, _reason = _run_hook(stdin_text, environ, load1=6.0, cores=24)
        assert code == 2

    def test_bar_override_nan_ignored(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        _write_plugin_file(home, "/x/omni/1.0")

        stdin_text = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
            }
        )
        environ = {
            "HOME": str(home),
            "ONEX_HEAVY_WORK_MAX_LOAD_PER_CORE": "nan",
        }
        # nan is not finite → bar falls back to 0.75; 6/24=0.25 < 0.75 → allow
        code, reason = _run_hook(stdin_text, environ, load1=6.0, cores=24)
        assert code == 0
        assert reason == ""

    def test_unreadable_json_returns_allow(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        _write_plugin_file(home, "/x/omni/1.0")

        code, reason = _run_hook(
            "not valid json{{{",
            {"HOME": str(home)},
            load1=60.0,
            cores=24,
        )
        assert code == 0
        assert reason == ""

    def test_non_bash_tool_returns_allow(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        _write_plugin_file(home, "/x/omni/1.0")

        stdin_text = json.dumps(
            {
                "tool_name": "Read",
                "tool_input": {"command": "pytest tests/"},
            }
        )
        code, reason = _run_hook(
            stdin_text,
            {"HOME": str(home)},
            load1=60.0,
            cores=24,
        )
        assert code == 0
        assert reason == ""

    def test_missing_plugin_file_uses_placeholder(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        home.mkdir()
        # No plugin file written

        stdin_text = json.dumps(
            {
                "tool_name": "Bash",
                "tool_input": {"command": "pytest tests/"},
            }
        )
        code, reason = _run_hook(
            stdin_text,
            {"HOME": str(home)},
            load1=60.0,
            cores=24,
        )
        assert code == 2
        assert _INSTALL_PATH_PLACEHOLDER in reason


# ---------------------------------------------------------------------------
# 6. AC3 - a recursive search rooted at the home folder is refused at any load
# ---------------------------------------------------------------------------

#: ``{home}`` is the home folder's absolute path and ``{user}`` its last part.
_HOME_ROOTED = [
    "grep -r needle ~",
    "grep -R needle ~/",
    "grep -rn needle $HOME",
    'grep --recursive -e needle "$HOME"',
    "grep -Irn needle ${{HOME}}/",
    "grep -d recurse needle {home}",
    "rgrep needle ~",
    "rg needle ~",
    "rg -g '*.py' needle {home}/",
    "rg --files ~",
    "rg -e needle $HOME",
    "find ~ -name x",
    'find "$HOME"',
    "find -L {home}/. -type f",
    "find ~/code/.. -name x",
    "find ~/* -name x",
    "find ~{user} -name x",
    "fd needle ~",
    "fdfind . $HOME",
    "fd --search-path ~ needle",
    "/usr/bin/find ~ -maxdepth 4",
    "sudo find ~ -name x",
    "timeout 600 find ~ -name x",
    "ls && find ~ -type f | head",
    "find ~ -name x 2>/dev/null &",
    "find ~ \\\n  -name x",
    "found=$(find ~ -name x)",
    "echo `rg needle ~`",
    "bash -c 'find ~ -name x'",
    "if true; then find ~; fi",
    "(cd ~ && fd needle)",
    "cd ~ && rg needle",
    "cd && grep -rn needle .",
    "cd $HOME; find -name x",
]

#: Commands that search the home folder only when they run in it.
_HOME_BY_CWD = [
    "rg needle",
    "rg needle .",
    "grep -r needle",
    "find -name x",
    "find . -name x",
    "fd needle",
]

_NOT_HOME_ROOTED = [
    "grep -r needle ~/code",
    "rg needle $HOME/code/",
    "find ~/.claude -name x",
    'fd needle "${{HOME}}/code"',
    "grep needle ~/.bashrc",
    "grep -r '~' {home}/code",
    'rg "$HOME" ~/code',
    "find ~ -maxdepth 1",
    "fd -d 1 needle ~",
    "rg --max-depth=1 needle ~",
    "ls ~",
    'echo "find ~"',
    "git commit -m 'refuse find ~'",
    "ssh host 'find ~'",
    "cd ~/code && rg needle",
    "cd ~ && cd code && grep -r needle .",
    "cat <<'EOF'\nfind ~\nEOF",
    "cd ~ && cat notes | rg needle",
    "cd ~ && rg needle < notes",
    "cd ~ && rg --version",
]


def _search_verdict(
    tmp_path: Path, command: str, *, cwd: str = "project"
) -> tuple[int, str]:
    """``decide`` on an idle host, with a temporary home folder holding ``code/``."""
    home = tmp_path / "someone"
    (home / "code").mkdir(parents=True, exist_ok=True)
    (tmp_path / "project").mkdir(exist_ok=True)
    payload: dict[str, object] = {
        "tool_name": "Bash",
        "tool_input": {"command": command.format(home=home, user=home.name)},
        "cwd": str(home if cwd == "home" else tmp_path / cwd),
    }
    return guard.decide(
        payload,
        load1=0.0,
        cores=24,
        bar=0.75,
        environ={"HOME": str(home)},
        install_path="/fake/install",
    )


@pytest.mark.parametrize("command", _HOME_ROOTED)
def test_home_folder_search_is_refused_at_any_load(
    tmp_path: Path, command: str
) -> None:
    code, reason = _search_verdict(tmp_path, command)
    assert code == 2
    assert "Name a folder" in reason


@pytest.mark.parametrize("command", _HOME_BY_CWD)
def test_home_folder_search_from_the_home_folder_is_refused(
    tmp_path: Path, command: str
) -> None:
    assert _search_verdict(tmp_path, command, cwd="home")[0] == 2
    assert _search_verdict(tmp_path, command, cwd="project") == (0, "")


@pytest.mark.parametrize("command", _NOT_HOME_ROOTED)
def test_home_folder_search_of_a_named_folder_passes(
    tmp_path: Path, command: str
) -> None:
    assert _search_verdict(tmp_path, command) == (0, "")


def test_home_folder_search_is_refused_through_run_hook(tmp_path: Path) -> None:
    stdin_text = json.dumps(
        {"tool_name": "Bash", "tool_input": {"command": "find ~ -name x"}}
    )
    code, reason = guard.run_hook(stdin_text, {"HOME": str(tmp_path)}, 0.0, 24)
    assert code == 2
    assert "Name a folder" in reason
