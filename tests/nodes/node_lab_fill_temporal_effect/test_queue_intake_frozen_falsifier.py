# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Queue load refuses a falsifier that names a new test file in a src-frozen repository (OMN-24639)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

FROZEN = "frozen-repo"
DECLARATION = """\
unlisted:
  destination: the repository that owns the capability
items:
  - id: node_moved
    prefixes: [tests/nodes/test_moved]
    destination: new-home
"""
#: The two recorded criteria lines, as their tickets quote them, the host name left out.
RECORDED_27988 = (
    "AC1: a workflow name absent from the wrapper's verdict table is refused at fire time with exit 78 "
    "-- falsifier: uv run pytest tests/test_morning_workflows_tick_verdict_table.py -q fails at the merge base"
)
RECORDED_26643 = (
    "AC1: a regression test built from the recorded host journal and lane guard lines (fixture path under tests/) "
    "fails on the current installer and passes on the fix -- falsifier: uv run pytest "
    "tests/test_lane_survives_serve_reinstall.py -q"
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        env=scrub_git_location_env(os.environ),
    )


def _clone(root: Path, name: str, files: dict[str, str]) -> None:
    repo = root / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "user.name=t",
        "commit",
        "-qm",
        "base",
    )
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")


def _load(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    criterion: str,
    *,
    repo: str = FROZEN,
    kind: str = "code",
) -> str:
    """What queue-load says about one line quoting ``criterion``, empty when it keeps it."""
    _clone(
        tmp_path,
        FROZEN,
        {
            "config/migration/destinations.yaml": DECLARATION,
            "tests/test_existing.py": "",
        },
    )
    _clone(tmp_path, "open-repo", {"README.md": "x\n"})
    brief = "\\n".join(
        (
            f"kind: {kind}",
            "Read at: 2026-12-23T00:00:00Z",
            "ticket-criteria: OMN-12345",
            f"> - [ ] {criterion}",
            "proves: AC1",
        )
    )
    source = tmp_path / "queue.tsv"
    source.write_text(
        "\t".join(("q-fix", "OMN-12345", repo, "lab", "-", brief, "sonnet")),
        encoding="utf-8",
    )
    store = InMemoryFloorStateStore()
    settings = {
        "max_running_lanes": 1,
        "runner": "/runner.py",
        "place_flags": ["--p"],
        "secret_folder": "/folder",
        "secret_names": [],
    }
    stored = tmp_path / "settings.json"
    stored.write_text(json.dumps(settings), encoding="utf-8")
    code = 0
    for verb, path in (("queue-settings", stored), ("queue-load", source)):
        parser = argparse.ArgumentParser()
        sub = parser.add_subparsers(dest="verb", required=True)
        for name in fill.VERBS:
            fill.add_arguments(sub.add_parser(name), name)
        argv = [verb, "--file", str(path), "--registry-root", str(tmp_path)]
        code = fill.run_verb(parser.parse_args(argv), store=store, environ={})
    said = capsys.readouterr()
    if code != fill.EXIT_LINE_REFUSED:
        assert code == 0
        return ""
    return said.out + said.err


@pytest.mark.parametrize(
    ("criterion", "path"),
    [
        (RECORDED_27988, "tests/test_morning_workflows_tick_verdict_table.py"),
        (RECORDED_26643, "tests/test_lane_survives_serve_reinstall.py"),
    ],
    ids=["omn-27988", "omn-26643"],
)
def test_frozen_falsifier_file_that_is_new_is_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    criterion: str,
    path: str,
) -> None:
    said = _load(tmp_path, capsys, criterion)
    assert "SRC-FROZEN-TEST" in said
    assert path in said
    assert "the repository that owns the capability" in said


def test_frozen_falsifier_file_refusal_names_the_item_destination(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    said = _load(
        tmp_path,
        capsys,
        "AC1: it holds -- falsifier: `uv run pytest ./tests/nodes/test_moved_x.py::test_a -q`",
    )
    assert "SRC-FROZEN-TEST" in said
    assert "new-home" in said


@pytest.mark.parametrize(
    ("criterion", "repo", "kind"),
    [
        (
            "AC1: it holds -- falsifier: uv run pytest tests/test_existing.py -q -k new",
            FROZEN,
            "code",
        ),
        (RECORDED_26643, "open-repo", "code"),
        (RECORDED_26643, FROZEN, "analysis"),
        (
            "AC1: tests/test_new.py is described -- falsifier: uv run pytest tests/test_existing.py -q",
            FROZEN,
            "code",
        ),
    ],
    ids=["existing-file", "repo-not-frozen", "read-only", "path-outside-falsifier"],
)
def test_frozen_falsifier_file_check_keeps_other_lines(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    criterion: str,
    repo: str,
    kind: str,
) -> None:
    assert _load(tmp_path, capsys, criterion, repo=repo, kind=kind) == ""
