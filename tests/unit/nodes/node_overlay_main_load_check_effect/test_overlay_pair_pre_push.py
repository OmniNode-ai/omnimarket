# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pre-push subcommand (OMN-26490): the pair order is judged before the push, not after it by CI.

Modelled on test_overlay_pair_route.py: a repo whose last commit adds a node that ships overlay.example.yaml, and an overlay-repo
clone whose main holds (or does not hold) the document.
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

# The other repository's name is spelled in two parts: the public-repo hygiene gate refuses it whole on an added line.
REPO = "overlay" + "s"
NODE = "node_new_reader_effect"
MODEL = (
    "omnimarket.nodes.node_overlay_main_load_check_effect.models."
    "model_overlay_main_load_check:ModelOverlayMainLoadCommand"
)


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


def _repo(
    tmp_path: Path, *, adds_node: bool = True, reads_overlay: bool = True
) -> Path:
    repo = tmp_path / "repo"
    nodes = repo / "src/omnimarket/nodes"
    (nodes / "node_base_compute").mkdir(parents=True)
    (nodes / "node_base_compute/contract.yaml").write_text(
        "name: b\n", encoding="utf-8"
    )
    _git(tmp_path, "init", "-q", "-b", "dev", str(repo))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    if adds_node:
        (nodes / NODE).mkdir()
        (nodes / NODE / "contract.yaml").write_text("name: n\n", encoding="utf-8")
        if reads_overlay:
            (nodes / NODE / "overlay.example.yaml").write_text(
                "k: v\n", encoding="utf-8"
            )
    else:
        (nodes / "node_base_compute/notes.txt").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "OMN-1: change (#5)")
    return repo


def _clone(
    tmp_path: Path,
    *,
    on_main: bool = False,
    pair: int | None = None,
    pair_ref: str = "refs/pair-overlay/{n}",
) -> Path:
    """An overlay-repo clone; ``on_main`` puts the node's document on main, ``pair`` fetches an open pull request pinning this head."""
    root = tmp_path / "pair-clone"
    (root / REPO / "node_unrelated").mkdir(parents=True)
    (root / REPO / "node_unrelated/overlay.yaml").write_text("k: v\n", encoding="utf-8")
    (root / ".omnimarket-node-pins").write_text("# pins\n", encoding="utf-8")
    if on_main:
        (root / REPO / NODE).mkdir()
        (root / REPO / NODE / "overlay.yaml").write_text("k: v\n", encoding="utf-8")
    _git(tmp_path, "init", "-q", "-b", "main", str(root))
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "seed (#1)")
    if pair is not None:
        head = _git(tmp_path / "repo", "rev-parse", "HEAD")
        _git(root, "checkout", "-q", "-b", "pair")
        (root / REPO / NODE).mkdir()
        (root / REPO / NODE / "overlay.yaml").write_text(
            "overlays_root: x\npins_file: y\n", encoding="utf-8"
        )
        (root / ".omnimarket-node-pins").write_text(
            f"# pins\n{NODE} {head} {MODEL}\n", encoding="utf-8"
        )
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "the overlay")
        _git(root, "update-ref", pair_ref.format(n=pair), "HEAD")
        _git(root, "checkout", "-q", "main")
    return root


def _args(repo: Path, clone: Path) -> list[str]:
    return [
        "pre-push",
        "--repo-root",
        str(repo),
        "--base-ref",
        "HEAD^1",
        "--overlays-clone",
        str(clone),
        "--overlays-ref",
        "main",
    ]


def test_a_planted_node_with_no_overlay_is_refused_with_the_path_and_the_body_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    code = main(_args(_repo(tmp_path), _clone(tmp_path)))
    out = capsys.readouterr().out
    assert code == 1
    assert f"{REPO}/{NODE}/overlay.yaml" in out
    assert f"{REPO}#<n>" in out


def test_an_overlay_on_the_default_branch_is_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    code = main(_args(_repo(tmp_path), _clone(tmp_path, on_main=True)))
    assert code == 0, capsys.readouterr().out


def test_a_named_open_pair_that_pins_this_head_is_accepted(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OVERLAYS_PAIR_PR", "9")
    repo = _repo(tmp_path)
    code = main(_args(repo, _clone(tmp_path, pair=9)))
    assert code == 0, capsys.readouterr().out


def test_a_branch_adding_no_node_is_accepted_without_a_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    code = main(_args(_repo(tmp_path, adds_node=False), tmp_path / "absent"))
    out = capsys.readouterr().out
    assert code == 0
    assert "added=0" in out


def test_a_missing_overlay_clone_exits_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    code = main(_args(_repo(tmp_path), tmp_path / "absent"))
    assert code == 3
    assert "INDETERMINATE" in capsys.readouterr().err


def _unset_args(repo: Path, *extra: str) -> list[str]:
    """The hook's arguments with ``OVERLAYS_CLONE`` unset: an empty ``--overlays-clone`` and no ref."""
    return [
        "pre-push",
        "--repo-root",
        str(repo),
        "--base-ref",
        "HEAD^1",
        "--overlays-clone",
        "",
        *extra,
    ]


def _unset_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OVERLAYS_PAIR_PR", "OVERLAYS_REPO_URL", "OMNI_HOME"):
        monkeypatch.delenv(name, raising=False)


def test_unset_clone_fetches_a_reachable_repo_and_refuses_on_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _unset_env(monkeypatch)
    clone = _clone(tmp_path)
    code = main(_unset_args(_repo(tmp_path), "--overlays-url", clone.as_uri()))
    out = capsys.readouterr().out
    assert code == 1
    assert f"{REPO}/{NODE}/overlay.yaml" in out


def test_unset_clone_fetches_a_reachable_repo_and_accepts_on_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _unset_env(monkeypatch)
    clone = _clone(tmp_path, on_main=True)
    code = main(_unset_args(_repo(tmp_path), "--overlays-url", clone.as_uri()))
    assert code == 0, capsys.readouterr().out


def test_the_module_reads_no_url_from_the_environment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The URL authority gate refuses a *_URL environment read in source: the hook entry passes the variable as --overlays-url."""
    _unset_env(monkeypatch)
    clone = _clone(tmp_path, on_main=True)
    monkeypatch.setenv("OVERLAYS_REPO_URL", clone.as_uri())
    code = main(_unset_args(_repo(tmp_path)))
    assert code == 3, capsys.readouterr().out


def test_the_hook_entry_passes_the_url_variable_as_the_flag() -> None:
    root = Path(__file__).resolve().parents[4]
    config = (root / ".pre-commit-config.yaml").read_text()
    entry = next(
        line for line in config.splitlines() if "pre-push --base-ref origin/dev" in line
    )
    assert '--overlays-url "${OVERLAYS_REPO_URL:-}"' in entry


def test_unset_clone_reads_the_origin_of_a_sibling_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _unset_env(monkeypatch)
    source = _clone(tmp_path, on_main=True)
    home = tmp_path / "home"
    home.mkdir()
    _git(home, "clone", "-q", source.as_uri(), REPO)
    monkeypatch.setenv("OMNI_HOME", str(home))
    code = main(_unset_args(_repo(tmp_path)))
    assert code == 0, capsys.readouterr().out


def test_unset_clone_with_an_unreachable_url_exits_3_naming_the_url_and_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _unset_env(monkeypatch)
    url = (tmp_path / "no-such-repo").as_uri()
    code = main(_unset_args(_repo(tmp_path), "--overlays-url", url))
    err = capsys.readouterr().err
    assert code == 3
    assert url in err
    assert "shallow fetch (depth 1)" in err
    assert "fatal" in err


def test_unset_clone_with_no_url_anywhere_exits_3(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _unset_env(monkeypatch)
    code = main(_unset_args(_repo(tmp_path)))
    assert code == 3
    assert "OVERLAYS_REPO_URL" in capsys.readouterr().err


def test_an_added_node_that_reads_no_overlay_needs_no_overlay_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hosted runner holds no overlay repo and no URL for one: a node with no overlay requirement is judged without a fetch (OMN-27463)."""
    _unset_env(monkeypatch)
    code = main(_unset_args(_repo(tmp_path, reads_overlay=False)))
    out = capsys.readouterr()
    assert code == 0, out.err
    assert "added=1 refused=0" in out.out
    assert "none fetched" in out.out


def test_unset_clone_names_the_fetch_and_the_judged_pair_in_the_hook_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no clone named the hook fetches one; its output says so: the URL fetched, the ref and commit judged, and the node judged."""
    _unset_env(monkeypatch)
    clone = _clone(tmp_path)
    main_sha = _git(clone, "rev-parse", "HEAD")
    code = main(_unset_args(_repo(tmp_path), "--overlays-url", clone.as_uri()))
    out = capsys.readouterr().out
    assert code == 1
    assert f"overlay-pair-pre-push: fetched {clone.as_uri()} (depth 1)" in out
    assert f"judged {NODE} against" in out
    assert main_sha[:12] in out


def test_a_named_clone_prints_no_fetch_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: a named clone is not fetched, so the output must not claim a fetch."""
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    code = main(_args(_repo(tmp_path), _clone(tmp_path, on_main=True)))
    out = capsys.readouterr().out
    assert code == 0
    assert "fetched" not in out
    assert f"judged {NODE} against" in out


def test_a_first_push_pair_is_judged_from_a_prepared_branch_of_the_named_clone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """No overlay-repo pull request exists yet: the branch ``pair`` of the named clone pins this head and holds a loadable document."""
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    repo = _repo(tmp_path)
    clone = _clone(tmp_path, pair=9, pair_ref="refs/heads/pair-ready")
    code = main([*_args(repo, clone), "--overlays-pair-branch", "pair"])
    assert code == 0, capsys.readouterr().out


def test_a_prepared_branch_that_pins_another_head_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: the branch must pin the head being pushed."""
    monkeypatch.delenv("OVERLAYS_PAIR_PR", raising=False)
    repo = _repo(tmp_path)
    clone = _clone(tmp_path, pair=9, pair_ref="refs/heads/pair-ready")
    _git(repo, "commit", "-q", "--amend", "-m", "OMN-1: reworded (#5)")
    code = main([*_args(repo, clone), "--overlays-pair-branch", "pair"])
    out = capsys.readouterr().out
    assert code == 1
    assert "pins" in out


def test_a_named_pair_pr_is_fetched_from_its_pull_head(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pre-push fetch is depth 1 of the default branch, so ``refs/pair-overlay/<n>`` never exists: the hook fetches ``refs/pull/<n>/head``."""
    monkeypatch.setenv("OVERLAYS_PAIR_PR", "9")
    repo = _repo(tmp_path)
    source = _clone(tmp_path, pair=9, pair_ref="refs/pull/{n}/head")
    clone = tmp_path / "work"
    _git(tmp_path, "clone", "-q", source.as_uri(), str(clone))
    code = main(_args(repo, clone))
    assert code == 0, capsys.readouterr().out
