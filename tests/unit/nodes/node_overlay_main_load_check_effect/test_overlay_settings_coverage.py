# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A node whose every required setting has a contract default or a settings store reference needs no overlay file (OMN-23963).

Operator ruling 2026-12-10T12:18:31Z: settings go in overlay files only to bootstrap or as default contract parameters; the rest lives in
the settings store. The check keeps refusing a node with a setting that has neither.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_overlay_main_load_check_effect.runtime_overlay_main_load_check import (
    main,
)

NODE = "node_door_effect"
DOCS = "docs"
EXAMPLE = "claims:\n  issuer: x\ntenants:\n  - id: 1\nlimits:\n  lease_s: 60\n"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _repo(tmp_path: Path, contract: str) -> Path:
    repo = tmp_path / "repo"
    nodes = repo / "src/omnimarket/nodes"
    (nodes / "node_base_compute").mkdir(parents=True)
    (nodes / "node_base_compute/contract.yaml").write_text(
        "name: b\n", encoding="utf-8"
    )
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (nodes / NODE).mkdir()
    (nodes / NODE / "contract.yaml").write_text(contract, encoding="utf-8")
    (nodes / NODE / "overlay.example.yaml").write_text(EXAMPLE, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OMN-1: add the node (#5)")
    return repo


def _empty_overlays(tmp_path: Path) -> Path:
    root = tmp_path / "main-checkout"
    (root / DOCS).mkdir(parents=True)
    _git(tmp_path, "init", "-q", "-b", "main", str(root))
    (root / DOCS / "node_unrelated").mkdir()
    (root / DOCS / "node_unrelated" / "overlay.yaml").write_text(
        "k: v\n", encoding="utf-8"
    )
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "seed (#1)")
    return root


def _run(repo: Path, checkout: Path) -> list[str]:
    return [
        "added-nodes",
        "--repo-root",
        str(repo),
        "--base-ref",
        "HEAD^1",
        "--overlays-root",
        str(checkout / DOCS),
        "--overlays-checkout",
        str(checkout),
    ]


def test_every_setting_a_default_or_a_store_reference_needs_no_overlay_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    contract = (
        "name: n\noverlay:\n  node: node_door_effect\n"
        "  defaults:\n    limits:\n      lease_s: 60\n"
        "  store_refs: [claims, tenants]\n"
    )
    repo = _repo(tmp_path, contract)

    code = main(_run(repo, _empty_overlays(tmp_path)))

    assert code == 0
    assert "overlay-required: added=1 refused=0" in capsys.readouterr().out


def test_a_setting_with_neither_default_nor_store_reference_is_still_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    contract = (
        "name: n\noverlay:\n  node: node_door_effect\n"
        "  defaults:\n    limits:\n      lease_s: 60\n"
        "  store_refs: [claims]\n"
    )
    repo = _repo(tmp_path, contract)

    code = main(_run(repo, _empty_overlays(tmp_path)))

    out = capsys.readouterr().out
    assert code == 1
    assert f"refused {NODE}" in out
    assert "tenants" in out
    assert "overlay-required: added=1 refused=1" in out


def test_a_contract_that_declares_nothing_is_refused_as_before(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    repo = _repo(tmp_path, "name: n\n")

    code = main(_run(repo, _empty_overlays(tmp_path)))

    assert code == 1
    assert "overlay-required: added=1 refused=1" in capsys.readouterr().out


def test_a_default_for_a_setting_the_example_does_not_name_covers_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    contract = (
        "name: n\noverlay:\n  node: node_door_effect\n"
        "  defaults:\n    other: {a: 1}\n  store_refs: [claims]\n"
    )
    repo = _repo(tmp_path, contract)

    code = main(_run(repo, _empty_overlays(tmp_path)))

    assert code == 1
    assert "overlay-required: added=1 refused=1" in capsys.readouterr().out
