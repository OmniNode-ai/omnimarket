# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The latest-core smoke names a symbol a core build no longer ships, offline.

Fixture (AC3): tests/ci/fixtures/latest_core_smoke/node_run_node_user/cli.py imports
``run_node_in_process`` from ``omnibase_core.cli.cli_run_node`` exactly as
node_onex_setup_effect/cli.py did when core removed it. The fake core is built in a
temp directory, so no network and no real core install is involved.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SMOKE = Path(__file__).resolve().parent / "latest_core_smoke.py"
FIXTURES = Path(__file__).parent / "fixtures" / "latest_core_smoke"
PACKAGE = "node_run_node_user"


def _fake_core(root: Path, *, symbols: tuple[str, ...]) -> Path:
    """Build a fake omnibase_core whose cli_run_node module defines only ``symbols``."""
    cli = root / "omnibase_core" / "cli"
    cli.mkdir(parents=True)
    (root / "omnibase_core" / "__init__.py").write_text("")
    (cli / "__init__.py").write_text("")
    body = "".join(
        f"def {name}(*args, **kwargs):\n    return None\n\n" for name in symbols
    )
    (cli / "cli_run_node.py").write_text(textwrap.dedent(body) or "# empty\n")
    return root


def _run_smoke(core_root: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join([str(core_root), str(FIXTURES)]),
    }
    return subprocess.run(
        [sys.executable, str(SMOKE), "--module", PACKAGE, *extra],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def _assert_ci_runs_the_smoke() -> None:
    """The smoke only guards a core removal when the required CI job runs it."""
    ci = (REPO / ".github" / "workflows" / "ci.yml").read_text()
    assert "latest-core-smoke:" in ci
    assert "tests/ci/latest_core_smoke.py" in ci


def test_synthetic_removal_makes_the_import_step_fail(tmp_path: Path) -> None:
    """A fake core build that lacks a symbol the node imports fails the smoke."""
    _assert_ci_runs_the_smoke()
    core = _fake_core(tmp_path / "core", symbols=("some_other_helper",))
    result = _run_smoke(core)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "LATEST-CORE-SMOKE FAIL" in result.stdout
    assert f"module={PACKAGE}.cli" in result.stdout


def test_failure_names_the_importing_file_and_line(tmp_path: Path) -> None:
    """A downstream break names the file and line that holds the import, so the refusal points at the fix."""
    core = _fake_core(tmp_path / "core", symbols=("some_other_helper",))
    result = _run_smoke(core)
    assert result.returncode == 1, result.stdout + result.stderr
    fail = next(
        line
        for line in result.stdout.splitlines()
        if line.startswith("LATEST-CORE-SMOKE FAIL")
    )
    assert re.search(r" at=\S*node_run_node_user/cli\.py:5 ", fail), fail


def test_synthetic_removal_control_passes_when_symbol_is_present(
    tmp_path: Path,
) -> None:
    """Positive control: the same fake core that keeps the symbol passes."""
    core = _fake_core(tmp_path / "core", symbols=("run_node_in_process",))
    result = _run_smoke(core)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout


def test_run_node_in_process_absent_is_named_and_exits_nonzero(tmp_path: Path) -> None:
    _assert_ci_runs_the_smoke()
    core = _fake_core(tmp_path / "core", symbols=())
    result = _run_smoke(core)
    assert result.returncode != 0
    assert "symbol=omnibase_core.cli.cli_run_node.run_node_in_process" in result.stdout


def test_run_node_in_process_present_passes(tmp_path: Path) -> None:
    core = _fake_core(tmp_path / "core", symbols=("run_node_in_process",))
    result = _run_smoke(core)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "modules_tried=2" in result.stdout


def test_no_walk_imports_only_the_package_so_the_cli_import_is_not_seen(
    tmp_path: Path,
) -> None:
    """Why the smoke walks submodules: a package-only import misses the incident."""
    core = _fake_core(tmp_path / "core", symbols=())
    result = _run_smoke(core, "--no-walk")
    assert result.returncode == 0


def test_empty_import_set_is_not_a_pass(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(SMOKE), "--group", "onex.nodes.no_such_group"],
        capture_output=True,
        text=True,
        env={"PATH": os.environ.get("PATH", "")},
        check=False,
        timeout=60,
    )
    assert result.returncode == 2, result.stdout + result.stderr


@pytest.mark.parametrize("path", [SMOKE])
def test_smoke_script_is_stdlib_only(path: Path) -> None:
    text = path.read_text()
    assert "import omnibase" not in text
    assert "import omnimarket" not in text


WORKFLOWS = REPO / ".github" / "workflows"


def test_ci_declares_the_latest_core_smoke_job_strict_and_required() -> None:
    """AC1: ci.yml has the job, the summary rules list it, the manifest requires it."""
    assert "latest-core-smoke:" in (WORKFLOWS / "ci.yml").read_text()
    rules = (REPO / "scripts" / "ci" / "ci_summary_rules.json").read_text()
    assert '"Latest Core Smoke"' in rules
    required = (REPO / ".github" / "required-checks.yaml").read_text()
    assert 'name: "Latest Core Smoke"' in required


def test_reusable_workflow_is_callable_from_a_core_pr() -> None:
    """AC4 precondition: the reusable workflow exists and is a workflow_call."""
    text = (WORKFLOWS / "latest-core-smoke-reusable.yml").read_text()
    assert "workflow_call" in text
    assert "tests/ci/latest_core_smoke.py" in text


# --- the smoke tests the core the change pins (OMN-19998) -------------------

PIN = Path(__file__).resolve().parent / "latest_core_pin.py"


def _run_pin(pyproject: Path) -> str:
    result = subprocess.run(
        [sys.executable, str(PIN), str(pyproject)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout.strip()


def test_pin_reader_returns_the_dev_merge_tag_spec(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        '[tool.uv.sources]\nomnibase-core = { git = "https://github.com/OmniNode-ai/omnibase_core.git", tag = "dev-20261120075721-2a9efbda3548" }\n'
    )
    assert _run_pin(pyproject) == (
        "omnibase-core @ git+https://github.com/OmniNode-ai/omnibase_core.git@dev-20261120075721-2a9efbda3548"
    )


def test_pin_reader_is_empty_without_a_git_source(tmp_path: Path) -> None:
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[tool.uv.sources]\nother = { git = "https://x/y.git" }\n')
    assert _run_pin(pyproject) == ""


def test_pin_reader_matches_this_repos_pin() -> None:
    spec = _run_pin(REPO / "pyproject.toml")
    assert spec.startswith("omnibase-core @ git+https://github.com/OmniNode-ai/")
    assert "@dev-" in spec


def test_ci_smoke_installs_the_pinned_spec_not_the_newest_release() -> None:
    ci = (WORKFLOWS / "ci.yml").read_text()
    job = ci[ci.index("  latest-core-smoke:") :]
    job = job[: job.index("Import every node entry point")]
    assert "tests/ci/latest_core_pin.py" in job
    assert '"${CORE_SPEC:-omnibase-core}"' in job
    assert "--no-deps omnibase-core\n" not in job


def test_pinned_core_missing_a_module_fails_the_smoke(tmp_path: Path) -> None:
    """Known bad: a pinned core without the module a node imports (lane_work) fails; with it, passes."""
    fixture = tmp_path / "fixtures" / "node_lane_work_user"
    fixture.mkdir(parents=True)
    (fixture / "__init__.py").write_text("")
    (fixture / "models.py").write_text(
        "from omnibase_core.models.lane_work import ModelLaneWork\n"
    )
    core = tmp_path / "core"
    models = core / "omnibase_core" / "models"
    models.mkdir(parents=True)
    (core / "omnibase_core" / "__init__.py").write_text("")
    (models / "__init__.py").write_text("")

    def run() -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", ""),
            "PYTHONPATH": os.pathsep.join([str(core), str(fixture.parent)]),
        }
        return subprocess.run(
            [sys.executable, str(SMOKE), "--module", "node_lane_work_user"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
            timeout=60,
        )

    bad = run()
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "symbol=omnibase_core.models.lane_work" in bad.stdout
    (models / "lane_work.py").write_text("class ModelLaneWork: ...\n")
    good = run()
    assert good.returncode == 0, good.stdout + good.stderr


def _run_smoke_package(
    package: str, root: Path = FIXTURES
) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(root)}
    return subprocess.run(
        [sys.executable, str(SMOKE), "--module", package],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=60,
    )


def test_bare_sibling_import_of_a_host_script_module_resolves() -> None:
    """A module that imports its own sibling file by bare name (host dir on sys.path) imports clean."""
    result = _run_smoke_package("node_host_sibling")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout


def test_bare_import_with_no_sibling_file_still_fails() -> None:
    """Negative control: a bare import that names no sibling file is still a named failure."""
    result = _run_smoke_package("node_host_missing")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "symbol=no_such_sibling_anywhere" in result.stdout
    assert "module=node_host_missing.compose" in result.stdout


def test_bare_sibling_import_resolves_for_an_installed_package(tmp_path: Path) -> None:
    """The CI smoke imports an installed dependency, whose files sit under site-packages."""
    site = tmp_path / "site-packages"
    shutil.copytree(FIXTURES / "node_host_sibling", site / "node_host_sibling")
    result = _run_smoke_package("node_host_sibling", site)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "failed=0" in result.stdout
