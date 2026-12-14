# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27154: the public boundary check refuses an added lab host name and an added lab-only node."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_public_boundary_check_compute.handlers.handler_public_boundary_check import (
    HandlerPublicBoundaryCheck,
)
from omnimarket.nodes.node_public_boundary_check_compute.models.model_public_boundary import (
    ModelAddedLine,
    ModelBoundaryRequest,
)
from omnimarket.nodes.node_public_boundary_check_compute.runtime_public_boundary_check import (
    main,
)
from tests.ci.lint_jobs import lint_steps

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]
_NODE = "omnimarket.nodes.node_public_boundary_check_compute"
_HOSTS = tuple("h" + d for d in ("051", "053", "201", "202"))


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "base")
    node = tmp_path / "src/omnimarket/nodes/node_plain_compute"
    node.mkdir(parents=True)
    (node / "handler.py").write_text("x = 1\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/old.md").write_text(f"old note on {_HOSTS[0]}\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def _put(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", rel)


def _run(repo: Path) -> int:
    return main(["--base-ref", "base", "--root", str(repo)])


@pytest.mark.parametrize("host", _HOSTS)
def test_added_file_naming_a_lab_host_is_refused(repo: Path, host: str, capsys) -> None:
    _put(repo, "docs/new.md", f"run it on {host} today\n")
    assert _run(repo) == 1
    assert "docs/new.md" in capsys.readouterr().out


def test_added_line_in_an_existing_file_is_refused(repo: Path) -> None:
    _put(repo, "docs/old.md", f"old note on {_HOSTS[0]}\nnew note on {_HOSTS[1]}\n")
    assert _run(repo) == 1


def test_existing_mention_left_alone_passes(repo: Path) -> None:
    _put(repo, "docs/other.md", "nothing here\n")
    assert _run(repo) == 0


def test_removing_a_mention_passes(repo: Path) -> None:
    _put(repo, "docs/old.md", "clean\n")
    assert _run(repo) == 0


def test_host_name_inside_a_longer_token_is_not_a_host(repo: Path) -> None:
    _put(repo, "docs/new.md", f"TD-{_HOSTS[2]}x and x{_HOSTS[2]}\n")
    assert _run(repo) == 0


def test_added_lab_only_node_is_refused(repo: Path, capsys) -> None:
    _put(repo, "src/omnimarket/nodes/node_lab_new_effect/handler.py", "x = 1\n")
    assert _run(repo) == 1
    assert "node_lab_new_effect" in capsys.readouterr().out


def test_added_file_in_an_existing_node_is_not_a_new_node(repo: Path) -> None:
    _put(repo, "src/omnimarket/nodes/node_plain_compute/more.py", "y = 2\n")
    assert _run(repo) == 0


def test_added_ordinary_node_passes(repo: Path) -> None:
    _put(repo, "src/omnimarket/nodes/node_plain_other_compute/handler.py", "x = 1\n")
    assert _run(repo) == 0


def test_base_that_moved_past_the_recorded_base_is_not_this_change(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "feature")
    _put(repo, "docs/feature.md", "plain note\n")
    _git(repo, "commit", "-q", "-m", "feature")
    _git(repo, "checkout", "-q", "base")
    _put(repo, "docs/landed_later.md", f"landed on {_HOSTS[1]}\n")
    _git(repo, "commit", "-q", "-m", "base moved")
    _git(repo, "tag", "recorded", "base~1")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge ref", "feature")
    assert main(["--base-ref", "recorded", "--root", str(repo)]) == 0


def test_merge_in_progress_of_the_moved_base_is_not_this_change(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "feature")
    _put(repo, "docs/feature.md", "plain note\n")
    _git(repo, "commit", "-q", "-m", "feature")
    _git(repo, "checkout", "-q", "base")
    _put(repo, "docs/landed_later.md", f"landed on {_HOSTS[1]}\n")
    _git(repo, "commit", "-q", "-m", "base moved")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "merge", "-q", "--no-commit", "--no-ff", "base")
    assert _run(repo) == 0


def test_unresolved_base_judges_nothing(repo: Path) -> None:
    assert main(["--base-ref", "nope", "--root", str(repo)]) == 0


def test_handler_names_each_refusal() -> None:
    result = HandlerPublicBoundaryCheck().handle(
        ModelBoundaryRequest(
            added_lines=(ModelAddedLine(path="a.md", text=f"on {_HOSTS[3]}"),),
            added_node_names=("node_operator_thing_effect", "node_fine_compute"),
        )
    )
    assert len(result.violations) == 2
    assert not result.clean


def test_pre_commit_hook_runs_the_check() -> None:
    config = yaml.safe_load((_ROOT / ".pre-commit-config.yaml").read_text("utf-8"))
    hooks = [
        h for r in config["repos"] for h in r["hooks"] if h["id"] == "lab-boundary"
    ]
    assert len(hooks) == 1
    assert _NODE in hooks[0]["entry"]
    assert "--base-ref" in hooks[0]["entry"]


def test_required_lint_job_runs_the_check_on_pull_requests() -> None:
    workflow = yaml.safe_load((_ROOT / ".github/workflows/ci.yml").read_text("utf-8"))
    steps = [s for s in lint_steps(workflow) if _NODE in str(s.get("run", ""))]
    assert len(steps) == 1
    assert "--base-ref" in steps[0]["run"]
    assert steps[0].get("continue-on-error") is not True
