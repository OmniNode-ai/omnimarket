# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``http-mounts`` check: an http_mount node that loads its overlay with no default needs the file on the overlay repository main (OMN-26490).

node_auth_provision_effect merged with no overlay on the overlay repository main; its example is all store references, so the added-nodes check
passed it, and dev answered 503. These tests run the check against that node's real contract (must fail) and against controls.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.adapter_git_overlay_history import (
    merged_pr_adds_overlay,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_http_mount_overlay_check import (
    HandlerHttpMountOverlayCheck,
    loads_overlay_without_default,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.models.model_overlay_required_check import (
    ModelOverlayRequiredCommand,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.runtime_overlay_main_load_check import (
    main,
)

REPO = Path(__file__).resolve().parents[4]
AUTH_NODE = "node_auth_provision_effect"
R = "overlay" + "s"  # the documents directory name the history reader looks for


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _judge(documents_root: Path, nodes: tuple[str, ...], body: str = "") -> bool:
    return (
        HandlerHttpMountOverlayCheck(merged_pr_adds=lambda *_: False)
        .handle(
            ModelOverlayRequiredCommand(
                repo_root=str(REPO),
                overlays_root=str(documents_root),
                nodes=nodes,
                pr_body=body,
            )
        )
        .ok
    )


def test_the_real_auth_provision_contract_fails_with_an_empty_overlay_tree(
    tmp_path: Path,
) -> None:
    assert _judge(tmp_path, (AUTH_NODE,)) is False


def test_the_real_auth_provision_contract_passes_when_its_overlay_exists(
    tmp_path: Path,
) -> None:
    (tmp_path / AUTH_NODE).mkdir()
    (tmp_path / AUTH_NODE / "overlay.yaml").write_text("k: v\n", encoding="utf-8")
    assert _judge(tmp_path, (AUTH_NODE,)) is True


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("def f():\n    return load_overlay()\n", True),
        ("def f():\n    return m.load_structured_overlay('n', M, e)\n", True),
        ("def f():\n    return load_overlay(default=None)\n", False),
        ("def f():\n    return App()\n", False),
    ],
)
def test_a_factory_needs_the_file_only_when_it_loads_with_no_default(
    source: str, expected: bool
) -> None:
    assert loads_overlay_without_default(source) is expected


def _repo(tmp_path: Path, factory_body: str, *, mount: bool = True) -> Path:
    repo = tmp_path / "repo"
    node = repo / "src/omnimarket/nodes/node_web_effect"
    node.mkdir(parents=True)
    (repo / "src/omnimarket/nodes/node_base_compute").mkdir()
    (repo / "src/omnimarket/nodes/node_base_compute/contract.yaml").write_text(
        "name: base\n", encoding="utf-8"
    )
    _git(tmp_path, "init", "-q", "-b", "main", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    (node / "app.py").write_text(factory_body, encoding="utf-8")
    contract = "name: node_web_effect\n"
    if mount:
        contract += (
            "http_mount:\n  factory: omnimarket.nodes.node_web_effect.app:create_app\n"
        )
    (node / "contract.yaml").write_text(contract, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OMN-1: add the node (#5)")
    return repo


def _store(tmp_path: Path, *, with_document: bool) -> Path:
    root = tmp_path / "overlay-repo-main"
    (root / f"{R}/node_unrelated").mkdir(parents=True)
    (root / f"{R}/node_unrelated/overlay.yaml").write_text("k: v\n", encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main", str(root))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "seed (#1)")
    if with_document:
        (root / f"{R}/node_web_effect").mkdir()
        (root / f"{R}/node_web_effect/overlay.yaml").write_text(
            "k: v\n", encoding="utf-8"
        )
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "add the document (#9)")
    return root


def _run(repo: Path, store: Path) -> int:
    os.environ["OVERLAY_DOCUMENTS_ROOT"] = str(store / R)
    os.environ["OVERLAY_CHECKOUT_ROOT"] = str(store)
    try:
        return main(["http-mounts", "--repo-root", str(repo), "--base-ref", "HEAD^1"])
    finally:
        del os.environ["OVERLAY_DOCUMENTS_ROOT"], os.environ["OVERLAY_CHECKOUT_ROOT"]


NEEDS = "def create_app():\n    return load_overlay()\n"


def test_a_changed_mount_node_with_no_overlay_fails_the_command(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    code = _run(_repo(tmp_path, NEEDS), _store(tmp_path, with_document=False))
    out = capsys.readouterr().out
    assert code == 1
    assert "refused node_web_effect" in out
    assert "http-mount-overlay: judged=1 refused=1" in out


def test_the_overlay_on_main_passes_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    assert _run(_repo(tmp_path, NEEDS), _store(tmp_path, with_document=True)) == 0


def test_a_factory_with_a_default_passes_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    repo = _repo(tmp_path, "def create_app():\n    return load_overlay(default=None)\n")
    assert _run(repo, _store(tmp_path, with_document=False)) == 0


def test_a_node_with_no_http_mount_passes_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PR_BODY", "")
    repo = _repo(tmp_path, NEEDS, mount=False)
    assert _run(repo, _store(tmp_path, with_document=False)) == 0


def test_a_named_merged_pull_request_satisfies_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # the overlay repository main holds no file at its tip for the node, but the named merged pull request added it: simulate by the history
    store = _store(tmp_path, with_document=True)
    assert merged_pr_adds_overlay(store, 9, "node_web_effect")
    (store / f"{R}/node_web_effect/overlay.yaml").unlink()
    _git(store, "add", "-A")
    _git(store, "commit", "-q", "-m", "remove for the test (#10)")
    repo = _repo(tmp_path, NEEDS)
    monkeypatch.setenv("PR_BODY", "")
    assert _run(repo, store) == 1
    monkeypatch.setenv("PR_BODY", f"pairs with {R}#9")
    assert _run(repo, store) == 0
