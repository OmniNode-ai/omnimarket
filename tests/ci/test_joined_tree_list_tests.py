# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The list tests run on the head joined with the base branch as it is now, and a red one stops the merge (OMN-28718).

A list test reads a committed list against the tree; ``tests/ci/list_test_selection.py`` finds them. Two changes can each pass one alone and fail it together. The
shell lines of the job are read out of ``.github/workflows/ci.yml`` and run in a small repository where that happens:
the base branch gains a list test after the pull request's head was made, and the head adds a file the list lacks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from scripts.ci.ci_summary_gate import (
    EXIT_FAILURE,
    EXIT_SUCCESS,
    GATE_JOBS,
    STRICT_GATE_JOBS,
    evaluate,
)
from tests.ci.list_test_selection import (
    is_list_file,
    list_tests,
    main,
    tracked_files,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_JOB_ID = "joined-tree-list-tests"
_JOB_NAME = "Joined Tree List Tests"
_JOIN_STEP = "Join the head with the base branch as it is now"
_RUN_STEP = "List tests on the joined tree"
_SELECTION = "tests/ci/list_test_selection.py"
_PLANTED_TEST = "tests/test_planted_list.py"
_PLANTED_TEST_SOURCE = """\
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_item_is_listed() -> None:
    listed = set((ROOT / "item_list.txt").read_text().split())
    assert {p.name for p in (ROOT / "items").iterdir()} - listed == set()
"""


def _workflow() -> dict[str, Any]:
    loaded = yaml.safe_load(
        (_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert isinstance(loaded, dict)
    return loaded


def _job() -> dict[str, Any]:
    job: dict[str, Any] = _workflow()["jobs"][_JOB_ID]
    return job


def _step(name: str) -> dict[str, Any]:
    found = [s for s in _job()["steps"] if s.get("name") == name]
    assert len(found) == 1, f"expected one step named {name!r}"
    step: dict[str, Any] = found[0]
    return step


def _env(extra: Mapping[str, str]) -> dict[str, str]:
    return {**scrub_git_location_env(os.environ), **extra}


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            *args,
        ],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return completed.stdout.strip()


def _write_files(root: Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _commit(root: Path, files: Mapping[str, str], message: str) -> str:
    _write_files(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", message)
    return _git(root, "rev-parse", "HEAD")


@dataclass(frozen=True)
class _PullRequest:
    """A clone of the pull request's head, whose origin moved its base branch after the clone was made."""

    clone: Path
    origin: Path
    head: str


def _pull_request(
    tmp_path: Path, head_files: Mapping[str, str], base_files: Mapping[str, str]
) -> _PullRequest:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    selection = (_ROOT / _SELECTION).read_text(encoding="utf-8")
    _commit(
        origin,
        {"items/a": "a\n", "item_list.txt": "a\n", _SELECTION: selection},
        "base",
    )
    _git(origin, "checkout", "-q", "-b", "change")
    head = _commit(origin, head_files, "head")
    _git(origin, "checkout", "-q", "dev")
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "-q", "--branch", "change", str(origin), str(clone))
    _commit(origin, base_files, "merged into the base after the head was checked out")
    return _PullRequest(clone, origin, head)


def _run_step(
    name: str, clone: Path, extra: Mapping[str, str]
) -> subprocess.CompletedProcess[str]:
    """Run a step's script as the runner does, with ``uv run`` answered by this interpreter."""
    script = (
        _step(name)["run"]
        .replace("uv run pytest", f'"{sys.executable}" -m pytest')
        .replace("uv run python", f'"{sys.executable}"')
    )
    bash = shutil.which("bash")
    assert bash is not None
    return subprocess.run(
        [bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=clone,
        capture_output=True,
        text=True,
        check=False,
        env=_env(extra),
    )


def _join(pr: _PullRequest) -> subprocess.CompletedProcess[str]:
    return _run_step(_JOIN_STEP, pr.clone, {"BASE_REF": "dev", "HEAD_SHA": pr.head})


def _list_tests(checkout: Path) -> subprocess.CompletedProcess[str]:
    return _run_step(
        _RUN_STEP,
        checkout,
        {
            "RUNNER_TEMP": str(checkout.parent),
            "PYTEST_ADDOPTS": "-p no:cacheprovider",
        },
    )


@pytest.mark.parametrize(
    "base_files",
    [
        pytest.param({_PLANTED_TEST: _PLANTED_TEST_SOURCE}, id="direct"),
        pytest.param(
            {
                "tests/__init__.py": "",
                "tests/catalog.py": 'NAME = "item_list.txt"\n',
                _PLANTED_TEST: "from tests.catalog import NAME\n"
                + _PLANTED_TEST_SOURCE.replace('"item_list.txt"', "NAME"),
            },
            id="imported",
        ),
        pytest.param(
            {
                "tests/item_records.yaml": "a\n",
                _PLANTED_TEST: _PLANTED_TEST_SOURCE.replace(
                    "item_list.txt", "tests/item_records.yaml"
                ),
            },
            id="records",
        ),
    ],
)
def test_a_planted_list_clash_is_red_on_the_joined_tree_only(
    tmp_path: Path, base_files: dict[str, str]
) -> None:
    pr = _pull_request(
        tmp_path,
        head_files={
            "items/b": "b\n",
            # A green test sorts first so running only the first file misses the clash.
            "tests/test_a_census.py": "def test_green() -> None:\n    pass\n",
        },
        base_files=base_files,
    )
    assert not (pr.clone / _PLANTED_TEST).exists()
    for side in (pr.clone, pr.origin):
        alone = _list_tests(side)
        assert alone.returncode == 0, alone.stdout + alone.stderr
    joined = _join(pr)
    assert joined.returncode == 0, joined.stderr
    result = _list_tests(pr.clone)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "test_every_item_is_listed" in result.stdout


def test_a_joined_tree_without_a_clash_passes(tmp_path: Path) -> None:
    pr = _pull_request(
        tmp_path,
        head_files={"items/b": "b\n", "item_list.txt": "a\nb\n"},
        base_files={_PLANTED_TEST: _PLANTED_TEST_SOURCE},
    )
    joined = _join(pr)
    assert joined.returncode == 0, joined.stderr
    result = _list_tests(pr.clone)
    assert result.returncode == 0, result.stdout + result.stderr


def test_a_head_that_does_not_join_is_red(tmp_path: Path) -> None:
    pr = _pull_request(
        tmp_path,
        head_files={"item_list.txt": "a\nhead\n"},
        base_files={"item_list.txt": "a\nbase\n"},
    )
    assert _join(pr).returncode != 0


def test_the_job_runs_for_a_pull_request_after_the_long_jobs() -> None:
    """It waits for the suite and the lint, so the base it joins is read near the end of the run."""
    job = _job()
    assert job["name"] == _JOB_NAME
    assert {"lint", "typecheck", "test"} <= set(job["needs"])
    assert _JOB_ID in _workflow()["jobs"]["ci-summary"]["needs"]
    assert "!github.event.pull_request.draft" in job["if"]
    assert "continue-on-error" not in job
    for name in (_JOIN_STEP, _RUN_STEP):
        step = _step(name)
        assert step["if"] == "github.event_name == 'pull_request'"
        assert "continue-on-error" not in step
    env = _step(_JOIN_STEP)["env"]
    assert env["BASE_REF"] == "${{ github.base_ref }}"
    assert env["HEAD_SHA"] == "${{ github.event.pull_request.head.sha }}"


def test_the_selection_fails_when_it_finds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git(tmp_path, "init", "-q")
    monkeypatch.chdir(tmp_path)
    assert main() == 1


def test_a_tree_with_no_list_test_is_red(tmp_path: Path) -> None:
    pr = _pull_request(tmp_path, head_files={"items/b": "b\n"}, base_files={"x": "x\n"})
    assert _join(pr).returncode == 0
    result = _list_tests(pr.clone)
    assert result.returncode != 0
    assert "passed" not in result.stdout


@pytest.mark.parametrize(
    "path",
    [
        "a/x_allowlist.yaml",
        "a/x_allow_list.yml",
        "a/x_baseline.json",
        "a/x_ceiling.toml",
        "a/x_census.txt",
        "docs/x_inventory.yaml",
        "scripts/x-ownership.yaml",
        "ratchet.yaml",
        "a/code_limit_list.txt",
        ".onex_ratchets/anything",
        "tests/ci/steps_before.txt",
        "tests/widgets/other_records.yaml",
    ],
)
def test_a_committed_list_file_is_seen(path: str) -> None:
    assert is_list_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "a/settings.yaml",
        "a/x_baseline.py",
        "a/x_baseline.yaml.bak",
        "src/notes.txt",
        "contracts/x_inventory.yaml",
        "tests/fixtures/x_baseline.json",
        ".github/x_baseline.yml",
    ],
)
def test_another_file_is_not_a_list(path: str) -> None:
    assert not is_list_file(path)


def test_which_test_files_are_list_tests(tmp_path: Path) -> None:
    naming = 'X = "scripts/x_baseline.txt"\n'
    bare = 'X = "x_baseline.txt"\n'
    plain = 'X = "other_x_baseline.txt"\n'
    files = {
        "scripts/x_baseline.txt": "",
        "tests/a/test_by_path.py": naming,
        "tests/test_by_name.py": bare,
        "tests/test_longer_name.py": plain,
        "tests/test_a_census.py": "",
        "tests/test_an_inventory.py": "",
        "tests/test_a_ratchet.py": "",
        "tests/test_a_burndown.py": "",
        "tests/inventory/test_other.py": "",
        "tests/helper_ratchet.py": naming,
        "src/test_in_src_ratchet.py": naming,
        "tests/test_data_ratchet.json": "",
    }
    _write_files(tmp_path, files)
    assert list_tests(tmp_path, list(files)) == [
        "tests/a/test_by_path.py",
        "tests/test_by_name.py",
        "tests/test_a_census.py",
        "tests/test_an_inventory.py",
        "tests/test_a_ratchet.py",
        "tests/test_a_burndown.py",
    ]


def test_only_tracked_readers_of_an_imported_list_are_selected(tmp_path: Path) -> None:
    files = {
        "validation/widget_baseline.yaml": "[]",
        "src/omnimarket/widgets/catalog.py": 'DATA = "validation/widget_baseline.yaml"',
        "tests/support.py": "from omnimarket.widgets.catalog import DATA",
        "tests/test_reader.py": "from tests.support import DATA",
        "tests/widgets/conftest.py": "from tests.support import DATA",
        "tests/widgets/display_test.py": "def test_display(): pass",
        "tests/test_unrelated.py": "from omnimarket.widgets import unrelated",
    }
    _write_files(tmp_path, files)
    (tmp_path / "tests/test_untracked.py").write_text(
        "from tests.support import DATA", encoding="utf-8"
    )
    assert list_tests(tmp_path, list(files)) == [
        "tests/test_reader.py",
        "tests/widgets/display_test.py",
    ]


def test_generic_test_data_does_not_match_other_directories(tmp_path: Path) -> None:
    files = {
        "tests/widgets/overlay.yaml": "[]",
        "tests/widgets/test_local.py": 'DATA = "overlay.yaml"',
        "tests/test_by_path.py": 'DATA = "tests/widgets/overlay.yaml"',
        "tests/test_unrelated.py": 'DATA = "overlay.yaml"',
        "tests/widgets/test_other_path.py": 'DATA = "other/overlay.yaml"',
        "tests/conftest.py": 'DATA = "overlay.yaml"',
    }
    _write_files(tmp_path, files)
    assert list_tests(tmp_path, list(files)) == [
        "tests/widgets/test_local.py",
        "tests/test_by_path.py",
    ]


def test_the_tree_of_this_repository_yields_its_list_tests() -> None:
    found = list_tests(_ROOT, tracked_files(_ROOT))
    assert {
        "tests/ci/test_check_unimported_handlers.py",
        "tests/ci/test_code_written_limit_list.py",
        "tests/ci/test_lint_split_omn24562.py",
        "tests/ci/test_no_lab_values_in_product_source_omn19184.py",
        "tests/delegation_golden/test_xfail_ratchet_omn19446.py",
        "tests/nodes/node_overlay_setting_set_effect/test_unsettable_record_omn28283.py",
        "tests/unit/contracts/test_landing_workflow_inventory.py",
        "tests/unit/scripts/test_tenant_schema_retired_omn17887.py",
        "tests/validators/test_handler_dispatch_entrypoint.py",
    } <= set(found)


def test_the_selection_prints_one_file_a_line(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(_ROOT)
    assert main() == 0
    assert capsys.readouterr().out.split() == list_tests(_ROOT, tracked_files(_ROOT))


def test_a_red_joined_run_turns_ci_summary_red() -> None:
    assert _JOB_NAME in STRICT_GATE_JOBS
    rows: list[dict[str, object]] = [
        {"name": gate, "status": "completed", "conclusion": "success"}
        for gate in (*GATE_JOBS, "Tests (Split 1/1)")
    ]
    code, report = evaluate(rows)
    assert code == EXIT_SUCCESS, report
    for conclusion in ("failure", "skipped"):
        for row in rows:
            if row["name"] == _JOB_NAME:
                row["conclusion"] = conclusion
        code, report = evaluate(rows)
        assert code == EXIT_FAILURE, report
        assert _JOB_NAME in report
