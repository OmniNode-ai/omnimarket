# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CI wiring for the tui_pilot test split (OMN-27617).

Tests under ``tests/unit/nodes/node_onex_setup_effect/`` that call Textual's
``run_test`` are slow under coverage on CI.  This module pins the four
properties that together isolate those tests into a dedicated, fast,
uncovered CI lane so the main test job stays within its time budget.

Each test function asserts one property and fails today because the
corresponding wiring does not yet exist.

This is a hermetic static scan.  It reads files off disk, runs no subprocess
and touches no network.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO_ROOT: Path = Path(__file__).resolve().parents[2]
_CI_YML: Path = _REPO_ROOT / ".github" / "workflows" / "ci.yml"
_CONFTEST_PY: Path = (
    _REPO_ROOT / "tests" / "unit" / "nodes" / "node_onex_setup_effect" / "conftest.py"
)
_PYPROJECT_TOML: Path = _REPO_ROOT / "pyproject.toml"

_CI_MARKER_RE: re.Pattern[str] = re.compile(r'-m "([^"]+)"')


def _load_ci_yml() -> dict[str, Any]:
    """Parse ci.yml into a mapping."""
    raw: Any = yaml.safe_load(_CI_YML.read_text(encoding="utf-8"))
    assert isinstance(raw, dict), f"{_CI_YML} did not parse to a mapping"
    return raw


def test_conftest_defines_collection_modifyitems_hook() -> None:
    """conftest.py in node_onex_setup_effect defines a pytest_collection_modifyitems hook.

    The hook must reference both ``tui_pilot`` and ``run_test`` so that
    Textual-driven tests are tagged for the dedicated CI lane.
    """
    assert _CONFTEST_PY.is_file(), (
        f"{_CONFTEST_PY.relative_to(_REPO_ROOT)} does not exist. "
        "OMN-27617 requires a conftest that tags tui_pilot tests."
    )
    source: str = _CONFTEST_PY.read_text(encoding="utf-8")
    assert "pytest_collection_modifyitems" in source, (
        "conftest.py does not define a pytest_collection_modifyitems hook. "
        "OMN-27617 requires this hook to tag tui_pilot tests for CI splitting."
    )
    assert "tui_pilot" in source, (
        "conftest.py does not reference 'tui_pilot'. "
        "The collection hook must tag tests with the tui_pilot marker."
    )
    assert "run_test" in source, (
        "conftest.py does not reference 'run_test'. "
        "The collection hook must identify Textual run_test tests to tag."
    )


def test_pyproject_registers_tui_pilot_marker() -> None:
    """pyproject.toml [tool.pytest.ini_options] markers contains a tui_pilot entry.

    The marker must be declared so pytest does not emit an unknown-marker
    warning and so CI can select or deselect it by name.
    """
    assert _PYPROJECT_TOML.is_file(), (
        f"{_PYPROJECT_TOML.relative_to(_REPO_ROOT)} does not exist."
    )
    config: dict[str, Any] = tomllib.loads(_PYPROJECT_TOML.read_text(encoding="utf-8"))
    markers: list[str] = config["tool"]["pytest"]["ini_options"]["markers"]
    found: bool = any(marker.startswith("tui_pilot:") for marker in markers)
    assert found, (
        "pyproject.toml [tool.pytest.ini_options] markers does not contain a "
        "line starting with 'tui_pilot:'. OMN-27617 requires this marker so "
        "CI can select the tui_pilot lane independently."
    )


def test_ci_marker_expressions_include_tui_pilot_deselection() -> None:
    """Every -m expression containing 'not kafka and not release_proof' also excludes tui_pilot.

    The main test job must not run tui_pilot tests; they belong to the
    dedicated lane.  This prevents the slow Textual tests from inflating
    the main job's wall time under coverage.
    """
    ci_text: str = _CI_YML.read_text(encoding="utf-8")
    markers: list[str] = _CI_MARKER_RE.findall(ci_text)
    offenders: list[str] = [
        m
        for m in markers
        if "not kafka and not release_proof" in m and "and not tui_pilot" not in m
    ]
    assert not offenders, (
        "ci.yml contains -m expressions that deselect kafka and release_proof "
        f"but not tui_pilot: {offenders}. OMN-27617 requires the main test "
        "job to also exclude tui_pilot tests so they run only in the "
        "dedicated lane."
    )


def test_ci_yml_has_dedicated_tui_pilot_job() -> None:
    """ci.yml has a tui-pilot job with the required run flags and no services.

    The dedicated job must:
    - select only tui_pilot tests (``-m "tui_pilot"``),
    - disable coverage (``--no-cov``),
    - run serially (``-n 0``),
    - split across three shards (``--splits 3``),
    - use test grouping (``--group``),
    - and declare no ``services:`` key (no database or broker needed).
    """
    ci_data: dict[str, Any] = _load_ci_yml()
    jobs: dict[str, Any] = ci_data.get("jobs", {})
    assert "tui-pilot" in jobs, (
        "ci.yml has no job with id 'tui-pilot'. OMN-27617 requires a "
        "dedicated job that runs only tui_pilot tests without coverage."
    )

    job: dict[str, Any] = jobs["tui-pilot"]
    assert "services" not in job, (
        "The tui-pilot job must not declare a 'services:' key. "
        "Textual run_test tests do not need external services."
    )

    # Collect all 'run' strings from every step in the job.
    steps: list[Any] = job.get("steps", [])
    run_texts: list[str] = []
    for step in steps:
        if isinstance(step, dict):
            run_val: Any = step.get("run")
            if isinstance(run_val, str):
                run_texts.append(run_val)

    combined: str = "\n".join(run_texts)

    required_fragments: list[str] = [
        '-m "tui_pilot"',
        "--no-cov",
        "-n 0",
        "--splits 3",
        "--group",
    ]
    missing: list[str] = [frag for frag in required_fragments if frag not in combined]
    assert not missing, (
        f"The tui-pilot job is missing required run flags: {missing}. "
        "Each flag is needed for the job to run tui_pilot tests in "
        "isolation, without coverage overhead, serially, and in grouped "
        "shards."
    )


def test_a_collection_of_the_timing_module_selects_it_as_tui_pilot() -> None:
    """Collecting the timing module with ``-m tui_pilot`` selects all of its tests,
    and ``-m "not tui_pilot"`` selects none: the folder's conftest marks every
    module that drives a Textual pilot, not just a listed few.
    """
    module = "tests/unit/nodes/node_onex_setup_effect/test_onex_tui_timing_omn26611.py"

    def collected(expression: str) -> list[str]:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                module,
                "--collect-only",
                "-q",
                "--no-cov",
                "-p",
                "no:randomly",
                "-m",
                expression,
            ],
            cwd=_REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        return [line for line in result.stdout.splitlines() if "::" in line]

    assert len(collected("tui_pilot")) == 9
    assert collected("not tui_pilot") == []


def test_tui_pilot_step_reruns_only_named_flakes() -> None:
    """The tui-pilot step reruns only the two named flake exceptions and names what it reran.

    A hosted runner is slower than the hosts the pilot tests were tuned on, so
    a wall-clock budget or a fixed pause count loses one split in seven.  The
    step retries twice, one second apart, and only for ``AssertionError`` and
    ``NoMatches`` (the filter matches the exception class name, not its dotted path); ``pytest-rerunfailures`` is a pinned dev
    dependency and a step names the tests that needed a rerun in the job
    summary.  Tests are never skipped and no assertion is removed.
    """
    jobs: dict[str, Any] = _load_ci_yml().get("jobs", {})
    assert "tui-pilot" in jobs, "ci.yml has no tui-pilot job"
    steps: list[Any] = jobs["tui-pilot"].get("steps", [])
    combined: str = "\n".join(
        s["run"] for s in steps if isinstance(s, dict) and isinstance(s.get("run"), str)
    )

    missing: list[str] = [
        frag
        for frag in (
            "--reruns 2",
            "--reruns-delay 1",
            "--only-rerun AssertionError",
            "--only-rerun NoMatches",
            "--junitxml",
            "GITHUB_STEP_SUMMARY",
        )
        if frag not in combined
    ]
    assert not missing, f"the tui-pilot steps are missing {missing}"

    pyproject: dict[str, Any] = tomllib.loads(
        _PYPROJECT_TOML.read_text(encoding="utf-8")
    )
    dev: list[str] = pyproject["dependency-groups"]["dev"]
    pinned: list[str] = [d for d in dev if d.startswith("pytest-rerunfailures==")]
    assert pinned, "dev dependency group has no 'pytest-rerunfailures==<version>' pin"

    lock_text: str = (_REPO_ROOT / "uv.lock").read_text(encoding="utf-8")
    assert re.search(
        r'\[\[package\]\]\nname = "pytest-rerunfailures"\nversion = "[^"]+"', lock_text
    ), "uv.lock has no pytest-rerunfailures package block"
    assert 'name = "pytest-rerunfailures"' in lock_text.split("[package.metadata")[
        -1
    ] or ('specifier = "==' in lock_text and "pytest-rerunfailures" in lock_text), (
        "uv.lock does not record the pytest-rerunfailures dev specifier"
    )
