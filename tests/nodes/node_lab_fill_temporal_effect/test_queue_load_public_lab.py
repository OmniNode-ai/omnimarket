# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""queue-load refuses a public repository's line that names a lab host or adds a lab node (OMN-27340)."""

from __future__ import annotations

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

# Built from pieces: this repository's files name no lab host and no new lab node.
HOST = "h" + "2" + "02"
NEW_NODE = "node_lab_" + "planted_effect"
OLD_NODE = "node_lab_" + "present_effect"


def _clone(root: Path) -> None:
    """A canonical clone of omnimarket whose ``origin/dev`` holds one lab node."""
    clone = root / "omnimarket"
    node = clone / "src" / "omnimarket" / "nodes" / OLD_NODE
    node.mkdir(parents=True)
    (node / "contract.yaml").write_text(f"name: {OLD_NODE}\n", encoding="utf-8")
    git = ["git", "-C", str(clone), "-c", "user.name=t", "-c", "user.email=t@t"]
    for args in (
        ["init", "-q"],
        ["add", "."],
        ["commit", "-qm", "seed", "--no-gpg-sign"],
        ["update-ref", "refs/remotes/origin/dev", "HEAD"],
    ):
        subprocess.run([*git, *args], check=True, capture_output=True)


def _load(
    tmp_path: Path, repo: str, task: str, capsys: pytest.CaptureFixture[str]
) -> tuple[int, str | None, str]:
    """Queue one line through ``queue-load``: the exit code, the stored line and the refusal's text."""
    brief = "\\n".join(
        [
            task,
            "Read at: 2026-12-24T10:00:00Z",
            "ticket-criteria: OMN-1",
            "> AC1: c -- falsifier: f",
            "proves: AC1",
        ]
    )
    queue_file = tmp_path / "queue.tsv"
    queue_file.write_text(
        f"q-a\tOMN-1\t{repo}\tlab\t-\t{brief}\tsonnet\n", encoding="utf-8"
    )
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in fill.VERBS:
        fill.add_arguments(sub.add_parser(verb), verb)
    store = InMemoryFloorStateStore()
    code = fill.run_verb(
        parser.parse_args(
            ["queue-load", "--file", str(queue_file), "--registry-root", str(tmp_path)]
        ),
        store=store,
        environ={},
    )
    answer = json.loads(capsys.readouterr().out)
    queue = HandlerFloorFillWorkQueue(
        store=store, now=lambda: datetime.now(UTC), lease_ttl_seconds=600
    )
    return code, queue.document("q-a"), " ".join(r["reason"] for r in answer["refused"])


@pytest.mark.parametrize(
    ("task", "named"),
    [
        (f"run the proof on {HOST}", HOST),
        (f"add the node {NEW_NODE}", NEW_NODE),
        (f"creates: omnimarket@dev:src/omnimarket/nodes/{NEW_NODE}/x.py", NEW_NODE),
    ],
)
def test_queue_load_refuses_a_public_lab_line_and_does_not_place_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], task: str, named: str
) -> None:
    _clone(tmp_path)
    code, stored, reason = _load(tmp_path, "omnimarket", task, capsys)
    assert code == 65
    assert stored is None
    assert "PUBLIC-LAB" in reason
    assert named in reason


@pytest.mark.parametrize(
    ("repo", "task"),
    [
        ("a_private_repo", f"run the proof on {HOST} and add {NEW_NODE}"),
        ("omnimarket", f"change the loader of {OLD_NODE}"),
        ("omnibase_infra", f"call {OLD_NODE} from the unit"),
        ("omnimarket", f"Evidence: the run on {HOST} exited 1\nfix the loader"),
    ],
)
def test_queue_load_stores_a_line_the_public_lab_rule_does_not_cover(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], repo: str, task: str
) -> None:
    _clone(tmp_path)
    code, stored, reason = _load(tmp_path, repo, task.replace("\n", "\\n"), capsys)
    assert (code, reason) == (0, "")
    assert stored is not None
