# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A consumer node that newly runs another node needs that node's overlay to be a declared setting (OMN-28242).

The branch-claim check started running the ledger rows loader as a process. No node was added, so the added-nodes judgement never
looked; the loader's overlay file was on the overlay repository's main, so it would have passed. A runtime pod reads the settings store and
holds no such file, the overlay was not a declared setting, and every pull request was posted did-not-run.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_node_source_reads import (
    overlay_reads_of_node,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.runtime_overlay_main_load_check import (
    main,
)

pytestmark = pytest.mark.unit

CHECK = "node_claim_check_effect"
LOADER = "node_rows_loader_effect"
READER = "node_rows_reader_effect"
SETTER = "node_overlay_setting_set_effect"
REPO_ROOT = Path(__file__).resolve().parents[4]

CONSUMER = "name: c\nevent_bus:\n  subscribe_topics: [onex.cmd.omnimarket.claim.v1]\n"
ON_DEMAND = "name: c\nevent_bus:\n  subscribe_topics: []\n"
SHARED = (
    f'import subprocess\n\nMODULE = "omnimarket.nodes.{LOADER}"\n\n'
    "def run() -> None:\n    subprocess.run([MODULE], check=False)\n"
)
USES_SHARED = "from omnimarket.handlers.rows_via_node import run\n"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(
    tmp_path: Path,
    *,
    settable: tuple[str, ...] = (),
    contract: str = CONSUMER,
    base_source: str = "X = 1\n",
    head_source: str = USES_SHARED,
    check_added_at_head: bool = False,
) -> Path:
    repo = tmp_path / "repo"
    nodes = repo / "src/omnimarket/nodes"
    _write(repo / "src/omnimarket/handlers/rows_via_node.py", SHARED)
    _write(nodes / LOADER / "contract.yaml", "name: l\n")
    _write(nodes / LOADER / "overlay.example.yaml", "journal_env: J\n")
    _write(
        nodes / LOADER / "runtime.py",
        f"from omnimarket.nodes.{READER}.overlay import load_overlay\n",
    )
    _write(nodes / READER / "contract.yaml", "name: r\n")
    _write(nodes / READER / "overlay.example.yaml", "page_size: 1\n")
    rows = "".join(f"  - overlay_id: {oid}\n    key: k\n" for oid in settable)
    _write(
        nodes / SETTER / "contract.yaml",
        "name: s\nsettable_settings:\n" + (rows or "  []\n"),
    )
    if not check_added_at_head:
        _write(nodes / CHECK / "contract.yaml", contract)
        _write(nodes / CHECK / "handlers/witness.py", base_source)
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _write(nodes / CHECK / "contract.yaml", contract)
    _write(nodes / CHECK / "handlers/witness.py", head_source + "Y = 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OMN-1: the check reads rows (#5)")
    return repo


def _overlays(tmp_path: Path) -> Path:
    """The overlay repository's main holds both files, as it did for the loader."""
    root = tmp_path / "main-checkout"
    for node in (LOADER, READER):
        _write(root / "docs" / node / "overlay.yaml", "k: v\n")
    return root


def _run(tmp_path: Path, repo: Path) -> int:
    checkout = _overlays(tmp_path)
    return main(
        [
            "added-nodes",
            "--repo-root",
            str(repo),
            "--base-ref",
            "HEAD^1",
            "--overlays-root",
            str(checkout / "docs"),
        ]
    )


def test_a_newly_run_node_whose_overlay_is_no_declared_setting_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _run(tmp_path, _repo(tmp_path))

    out = capsys.readouterr().out
    assert code == 1
    assert f"refused {CHECK}: {LOADER}" in out
    assert f"refused {CHECK}: {READER}" in out
    assert "settable_settings" in out


def test_declared_settings_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _run(tmp_path, _repo(tmp_path, settable=(LOADER, READER)))

    assert code == 0, capsys.readouterr().out


def test_a_dependency_the_base_already_had_is_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _run(tmp_path, _repo(tmp_path, base_source=USES_SHARED))

    assert code == 0, capsys.readouterr().out


def test_a_node_that_consumes_no_topic_is_not_judged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _run(tmp_path, _repo(tmp_path, contract=ON_DEMAND))

    assert code == 0, capsys.readouterr().out


def test_an_added_consumer_node_is_judged_the_same(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _run(tmp_path, _repo(tmp_path, check_added_at_head=True))

    out = capsys.readouterr().out
    assert code == 1
    assert f"refused {CHECK}: {LOADER}" in out


def test_the_branch_claim_check_reads_the_two_ledger_overlays() -> None:
    """The real tree: the dependency that shipped unjudged is one this reading finds."""
    nodes = REPO_ROOT / "src/omnimarket/nodes"
    files = tuple(
        p.relative_to(REPO_ROOT).as_posix()
        for p in sorted((nodes / "node_branch_claim_check_effect").rglob("*.py"))
    )

    def read(path: str) -> str | None:
        target = REPO_ROOT / path
        return target.read_text(encoding="utf-8") if target.is_file() else None

    def list_node(node: str) -> tuple[str, ...]:
        if node == "node_branch_claim_check_effect":
            return files
        return tuple(
            p.relative_to(REPO_ROOT).as_posix() for p in (nodes / node).rglob("*.py")
        )

    reads = overlay_reads_of_node("node_branch_claim_check_effect", read, list_node)

    assert {
        "node_ledger_rows_loader_effect",
        "node_work_ledger_reader_effect",
    } <= reads
