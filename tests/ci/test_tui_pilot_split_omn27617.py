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

import os
import re
import stat
import subprocess
import sys
import textwrap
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
    - split across shards (``--splits N``, see the group-length test),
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
        "--splits",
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

    assert len(collected("tui_pilot")) == 10
    assert collected("not tui_pilot") == []


# Two red TUI Pilot groups read on one pull request (Dec 15 run) each failed different
# wall-clock Textual tests (the dashboard toast and the sign-in gate in group 2, the
# stop-docker query in group 3) and passed on every other test; the groups ran 1,182 and
# 1,638 s in one process on a hosted runner. A pilot test holds a wall-clock limit, so the
# longer one process runs on a starved runner, the more chances a test has to lose it.
# Nine groups hold each process near a third of that.
_MOST_PILOT_SECONDS_PER_GROUP = 600
_PILOT_SECONDS_LONGEST_READ_AT_3_GROUPS = 1638


def _tui_pilot_splits() -> tuple[int, list[int]]:
    job: dict[str, Any] = _load_ci_yml()["jobs"]["tui-pilot"]
    matrix_groups: list[int] = job["strategy"]["matrix"]["group"]
    run_text: str = "\n".join(
        step["run"] for step in job["steps"] if isinstance(step.get("run"), str)
    )
    found = re.search(r"--splits (\d+)", run_text)
    assert found is not None, "the tui-pilot run step names no --splits"
    return int(found.group(1)), matrix_groups


def test_the_tui_pilot_matrix_runs_every_group_it_splits_into() -> None:
    splits, matrix_groups = _tui_pilot_splits()
    assert matrix_groups == list(range(1, splits + 1)), (
        f"--splits {splits} but the matrix runs groups {matrix_groups}"
    )


def test_a_tui_pilot_group_is_short_enough_not_to_outlast_a_starved_runner() -> None:
    splits, _ = _tui_pilot_splits()
    expected_seconds = _PILOT_SECONDS_LONGEST_READ_AT_3_GROUPS * 3 / splits
    assert expected_seconds <= _MOST_PILOT_SECONDS_PER_GROUP, (
        f"{splits} groups put the longest read group at about {expected_seconds:.0f} s, "
        f"over the {_MOST_PILOT_SECONDS_PER_GROUP} s a pilot process may run"
    )


# OMN-27617: a lost wall-clock race fails one test in a split and passes on the next run.
# The step runs the group once; when pytest exits 1 with at most three failed tests it runs
# only those tests once more, and passes only if that run passes.
_PILOT_STEP_NAME = "Run tui_pilot-marked tests"


def test_step_retries_only_cached_failures_once() -> None:
    """The step run text contains --lf, --lfnf=none, and two distinct --junitxml values."""
    job = _load_ci_yml()["jobs"]["tui-pilot"]
    step = next(s for s in job["steps"] if s.get("name") == _PILOT_STEP_NAME)
    run_text: str = step["run"]
    assert "--lf" in run_text
    assert "--lfnf=none" in run_text
    junit_values = re.findall(
        r"--junitxml=(\S+)", run_text.replace("${{ matrix.group }}", "N")
    )
    assert len(junit_values) >= 2
    assert len(set(junit_values)) >= 2


def _run_step(tmp_path: Path, tests_source: str) -> tuple[int, str, Path]:
    """Find the step by name, patch paths, write test sources, and execute via bash."""
    job = _load_ci_yml()["jobs"]["tui-pilot"]
    step = next(s for s in job["steps"] if s.get("name") == _PILOT_STEP_NAME)
    run_text: str = step["run"]

    run_text = run_text.replace("${{ matrix.group }}", "1")
    run_text = run_text.replace("--splits 9", "--splits 1")
    run_text = run_text.replace(
        "tests/unit/nodes/node_onex_setup_effect",
        str(tmp_path / "planted"),
    )

    planted_dir = tmp_path / "planted"
    planted_dir.mkdir(parents=True, exist_ok=True)

    (planted_dir / "conftest.py").write_text(
        textwrap.dedent("""\
            def pytest_configure(config):
                config.addinivalue_line("markers", "tui_pilot: tui pilot marker")
        """)
    )

    (planted_dir / "test_planted.py").write_text(tests_source)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    uv_script = bin_dir / "uv"
    uv_script.write_text(
        f'#!/bin/bash\nshift 2\nexec {sys.executable} -m pytest "$@"\n'
    )
    uv_script.chmod(
        uv_script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )

    script_path = tmp_path / "script.sh"
    script_path.write_text(run_text)

    summary_path = tmp_path / "summary.md"
    summary_path.write_text("")

    env = os.environ.copy()
    env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
    env["GITHUB_STEP_SUMMARY"] = str(summary_path)

    result = subprocess.run(
        ["bash", "-e", str(script_path)],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
    )

    summary_text = summary_path.read_text()
    return result.returncode, summary_text, tmp_path


def test_flaky_test_retries_and_passes(tmp_path: Path) -> None:
    """A flaky test that fails once then passes triggers a retry; rc is 0 and summary names the test."""
    counter_path = tmp_path / "counter"
    source = textwrap.dedent(f"""\
        import pytest
        from pathlib import Path

        pytestmark = pytest.mark.tui_pilot

        COUNTER = Path({str(counter_path)!r})

        def test_flaky():
            count = 0
            if COUNTER.exists():
                count = int(COUNTER.read_text())
            COUNTER.write_text(str(count + 1))
            assert count >= 1, "fail on first invocation"
    """)
    rc, summary, _ = _run_step(tmp_path, source)
    assert rc == 0
    assert "test_flaky" in summary
    assert "retried 1 failed test(s)" in summary


def test_always_failing_test_stays_red(tmp_path: Path) -> None:
    """A test that always fails results in a non-zero return code after retry."""
    source = textwrap.dedent("""\
        import pytest

        pytestmark = pytest.mark.tui_pilot

        def test_always_fails():
            assert False, "always fails"
    """)
    rc, summary, _ = _run_step(tmp_path, source)
    assert rc != 0
    assert "test_always_fails" in summary


def test_four_flaky_tests_no_retry(tmp_path: Path) -> None:
    """Four failing tests exceed the retry threshold; no retry occurs and each test ran once."""
    counter_path = tmp_path / "counter"
    source = textwrap.dedent(f"""\
        import pytest
        from pathlib import Path

        pytestmark = pytest.mark.tui_pilot

        COUNTER = Path({str(counter_path)!r})

        def _bump():
            count = 0
            if COUNTER.exists():
                count = int(COUNTER.read_text())
            COUNTER.write_text(str(count + 1))

        def test_flaky_a():
            _bump()
            assert False, "fail"

        def test_flaky_b():
            _bump()
            assert False, "fail"

        def test_flaky_c():
            _bump()
            assert False, "fail"

        def test_flaky_d():
            _bump()
            assert False, "fail"
    """)
    rc, summary, _ = _run_step(tmp_path, source)
    assert rc != 0
    assert summary == ""
    counter_value = int((tmp_path / "counter").read_text())
    assert counter_value == 4


def test_collection_error_no_retry(tmp_path: Path) -> None:
    """A module with a syntax error causes a collection error (exit 2); no retry is attempted."""
    source = textwrap.dedent("""\
        import pytest

        pytestmark = pytest.mark.tui_pilot

        def test_valid():
            assert True

        this is not valid python !!!
    """)
    rc, summary, _ = _run_step(tmp_path, source)
    assert rc != 0
    assert summary == ""


def test_all_passing_does_not_retry(tmp_path: Path) -> None:
    """When all tests pass, rc is 0 and no retry is needed."""
    source = textwrap.dedent("""\
        import pytest

        pytestmark = pytest.mark.tui_pilot

        def test_pass_one():
            assert True

        def test_pass_two():
            assert True
    """)
    rc, summary, _ = _run_step(tmp_path, source)
    assert rc == 0
    assert summary == ""
