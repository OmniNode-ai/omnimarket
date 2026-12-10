# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The lab boundary gate refuses a tracked lab host name and a new lab-only node (OMN-27154)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

pytestmark = pytest.mark.unit

_SCRIPT = (
    Path(__file__).resolve().parents[2] / "scripts" / "ci" / "check_lab_boundary.py"
)
_HOST = "h" + "201"


def _load_module():
    spec = importlib.util.spec_from_file_location("check_lab_boundary", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def gate(tmp_path, monkeypatch):
    module = _load_module()
    monkeypatch.setattr(module, "BASELINE_PATH", tmp_path / "baseline.json")
    repo = tmp_path / "repo"
    (repo / "src/omnimarket/nodes/node_plain_compute").mkdir(parents=True)
    (repo / "src/omnimarket/nodes/node_plain_compute/handler.py").write_text("x = 1\n")
    subprocess.run(
        ["git", "init", "-q", str(repo)],
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    module.REPO = repo
    return module


def _track(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    subprocess.run(
        ["git", "-C", str(repo), "add", rel],
        check=True,
        env=scrub_git_location_env(os.environ),
    )


def _run(gate) -> int:
    return gate.main(["--root", str(gate.REPO)])


def test_clean_tree_passes(gate) -> None:
    _track(gate.REPO, "docs/a.md", "nothing here\n")
    assert _run(gate) == 0


def test_new_file_naming_a_lab_host_is_refused(gate, capsys) -> None:
    _track(gate.REPO, "docs/a.md", f"run it on {_HOST} today\n")
    assert _run(gate) == 1
    assert "docs/a.md" in capsys.readouterr().err


def test_host_name_inside_a_longer_token_is_not_a_host(gate) -> None:
    _track(gate.REPO, "docs/a.md", f"TD-{_HOST}x and x{_HOST}\n")
    assert _run(gate) == 0


def test_pinned_file_passes_until_its_count_grows(gate) -> None:
    _track(gate.REPO, "docs/a.md", f"{_HOST}\n")
    assert gate.main(["--root", str(gate.REPO), "--write-baseline"]) == 0
    assert _run(gate) == 0
    _track(gate.REPO, "docs/a.md", f"{_HOST}\n{_HOST}\n")
    assert _run(gate) == 1


def test_new_lab_only_node_is_refused(gate, capsys) -> None:
    _track(gate.REPO, "src/omnimarket/nodes/node_lab_new_effect/handler.py", "x = 1\n")
    assert _run(gate) == 1
    assert "node_lab_new_effect" in capsys.readouterr().err


def test_pinned_lab_only_node_passes(gate) -> None:
    _track(gate.REPO, "src/omnimarket/nodes/node_lab_old_effect/handler.py", "x = 1\n")
    assert gate.main(["--root", str(gate.REPO), "--write-baseline"]) == 0
    assert _run(gate) == 0
    _track(
        gate.REPO, "src/omnimarket/nodes/node_host_new_compute/handler.py", "x = 1\n"
    )
    assert _run(gate) == 1


def test_baseline_refuses_to_grow(gate) -> None:
    _track(gate.REPO, "docs/a.md", f"{_HOST}\n")
    assert gate.main(["--root", str(gate.REPO), "--write-baseline"]) == 0
    _track(gate.REPO, "docs/b.md", f"{_HOST}\n")
    assert gate.main(["--root", str(gate.REPO), "--write-baseline"]) == 1
    assert (
        gate.path_key("docs/b.md")
        not in json.loads(gate.BASELINE_PATH.read_text())["host_files"]
    )


def test_stale_pin_is_refused_so_the_baseline_shrinks(gate) -> None:
    _track(gate.REPO, "docs/a.md", f"{_HOST}\n")
    assert gate.main(["--root", str(gate.REPO), "--write-baseline"]) == 0
    _track(gate.REPO, "docs/a.md", "clean\n")
    assert _run(gate) == 1
    assert gate.main(["--root", str(gate.REPO), "--write-baseline"]) == 0
    assert _run(gate) == 0
