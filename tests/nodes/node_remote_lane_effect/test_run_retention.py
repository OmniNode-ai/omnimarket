# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run retention preserves evidence before removing a closed lane's scratch trees."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_remote_lane_effect.run_retention import _FINAL, retain_run

from .retention_launch import ignore, quiet_program, script_host, start_run


@pytest.fixture(autouse=True)
def _scripted_host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    script_host(monkeypatch, tmp_path)


def _git(tree: Path, *args: str) -> str:
    """Exercise real repositories without inheriting the lane's git routing."""
    done = subprocess.run(
        ["git", "-C", str(tree), *args],
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout


@pytest.fixture
def clone(run):
    """The run folder is itself the linked worktree of its owner clone."""
    return run


def _standalone_clone(tree: Path, tmp_path: Path) -> None:
    """A plain clone standing where the linked worktree was."""
    import shutil

    shutil.rmtree(tree)
    _git(tmp_path, "clone", str(tmp_path / "launch-origin.git"), str(tree))


@pytest.mark.parametrize(
    "state", ["clean", "modified", "staged", "untracked", "unpushed", "unfinished"]
)
def test_finished_clone_retention_checks_work_and_remote_commits(clone, state):
    root, tree, ctx, receipt, ledger = clone
    if state in {"modified", "staged", "unpushed"}:
        (tree / "report.md").write_text("local work")
    if state in {"staged", "unpushed"}:
        _git(tree, "add", "report.md")
    if state == "unpushed":
        _git(
            tree,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-m",
            "local",
        )
    if state == "untracked":
        (tree / "draft.txt").write_text("local work")
    if state == "unfinished":
        with pytest.raises(ValueError, match="ownership"):
            retain_run(root, receipt, ledger.splitlines()[0], delete=True)
        assert tree.exists()
        assert ctx.exists()
        return
    result = retain_run(root, receipt, ledger, delete=True)
    if state == "clean":
        assert Path(result["archive"], "receipt.json").is_file()
        assert result["removed"] == ["run-1"]
        assert not tree.exists()
        assert ctx.exists()
    else:
        assert result["removed"] == []
        reason = "unpushed-commits" if state == "unpushed" else "uncommitted-changes"
        assert reason in result["kept"]["run-1"]
        assert tree.exists()
        assert ctx.exists()


@pytest.mark.parametrize("head", ["detached", "no-upstream"])
def test_remote_reachable_clone_needs_no_tracking_branch(clone, head):
    root, tree, _ctx, receipt, ledger = clone
    if head == "detached":
        _git(tree, "checkout", "--detach", "HEAD")
    else:
        _git(tree, "checkout", "-b", "no-upstream")
    assert retain_run(root, receipt, ledger, delete=True)["removed"] == ["run-1"]


def test_a_commit_left_on_another_branch_comes_back_from_the_bundle(clone, tmp_path):
    root, tree, ctx, receipt, ledger = clone
    _git(tree, "checkout", "-b", "local")
    _git(
        tree,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "commit",
        "--allow-empty",
        "-m",
        "local",
    )
    left = _git(tree, "rev-parse", "HEAD").strip()
    _git(tree, "checkout", "--detach", "origin/main")
    result = retain_run(root, receipt, ledger, delete=True)
    assert result["removed"] == ["run-1"]
    assert not tree.exists()
    assert ctx.exists()
    fresh = tmp_path / "fresh.git"
    _git(tmp_path, "clone", "--bare", str(tmp_path / "launch-origin.git"), str(fresh))
    _git(fresh, "bundle", "unbundle", str(Path(result["archive"], "commits.bundle")))
    _git(fresh, "rev-list", "--objects", left)


def test_clone_holding_a_peer_worktree_git_dir_is_kept(clone, tmp_path):
    root, tree, ctx, receipt, ledger = clone
    _standalone_clone(tree, tmp_path)
    peer = tmp_path / "peer"
    _git(tree, "worktree", "add", "--detach", str(peer), "HEAD")
    result = retain_run(root, receipt, ledger, delete=True)
    assert result["kept"]["run-1"] == "no-creation-proof"
    assert tree.exists()
    assert ctx.exists()
    assert _git(peer, "rev-parse", "HEAD") == _git(tree, "rev-parse", "HEAD")


def test_clean_linked_tree_with_git_metadata_outside_the_run_is_removed(clone):
    root, tree, ctx, receipt, ledger = clone
    assert (tree / ".git").is_file()
    result = retain_run(root, receipt, ledger, delete=True)
    assert result["removed"] == ["run-1"]
    assert not tree.exists()
    assert ctx.exists()
    assert _git(Path(receipt["clone"]), "rev-parse", "HEAD")


@pytest.mark.parametrize("state", ["clean", "dirty", "unpushed"])
def test_any_ignored_nested_clone_keeps_the_run_folder(clone, state):
    root, tree, ctx, receipt, ledger = clone
    nested = tree / "nested"
    _git(root, "clone", receipt["clone"], str(nested))
    ignore(tree, "nested/")
    if state == "dirty":
        (nested / "report.md").write_text("nested work")
    if state == "unpushed":
        _git(
            nested,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "nested",
        )
    assert not _git(tree, "status", "--porcelain")
    result = retain_run(root, receipt, ledger, delete=True)
    assert result["removed"] == []
    assert result["kept"]["run-1"] == "nested-repository"
    assert tree.exists()
    assert ctx.exists()


def test_clone_without_remote_refs_is_kept(clone):
    root, tree, ctx, receipt, ledger = clone
    _git(tree, "remote", "remove", "origin")
    result = retain_run(root, receipt, ledger, delete=True)
    assert "unpushed-commits" in result["kept"]["run-1"]
    assert tree.exists()
    assert ctx.exists()


def test_clone_with_hidden_untracked_files_is_kept(clone):
    root, tree, ctx, receipt, ledger = clone
    _git(tree, "config", "status.showUntrackedFiles", "no")
    (tree / "draft.txt").write_text("local work")
    assert not _git(tree, "status", "--porcelain")
    result = retain_run(root, receipt, ledger, delete=True)
    assert "uncommitted-changes" in result["kept"]["run-1"]
    assert tree.exists()
    assert ctx.exists()


def test_a_link_in_the_context_folder_leaves_that_folder_as_it_was(clone):
    root, tree, ctx, receipt, ledger = clone
    metadata = ctx / "git-common"
    metadata.mkdir()
    (metadata / ".git").symlink_to(tree / ".git", target_is_directory=True)
    result = retain_run(root, receipt, ledger, delete=True)
    assert result["removed"] == ["run-1"]
    assert (metadata / ".git").is_symlink()
    assert (ctx / "result.txt").read_text() == "done"


def test_unreadable_git_status_preserves_both_trees(clone, monkeypatch):
    from omnimarket.nodes.node_remote_lane_effect.handlers import (
        handler_retention_effects,
    )

    root, tree, ctx, receipt, ledger = clone

    def timeout(*args):
        raise subprocess.TimeoutExpired("git", 30)

    monkeypatch.setattr(handler_retention_effects, "_git", timeout)
    result = retain_run(root, receipt, ledger, delete=True)
    assert result["removed"] == []
    assert result["kept"]["run-1"]
    assert tree.exists()
    assert ctx.exists()


@pytest.fixture
def run(tmp_path: Path):
    root = tmp_path / "lab-run"
    tree = root / "runs/run-1"
    ctx = root / "runs/run-1.ctx"
    ctx.mkdir(parents=True)
    (ctx / "result.txt").write_text("done")
    receipt = {
        "run_id": "run-1",
        "lane": "lane-1",
        "final": True,
        "status": "done",
        "ended_at": "2026-10-24T00:00:00Z",
        "report": str(tree / "report.md"),
        "result": "LANE_RESULT outcome=done",
    }
    ledger = "2026-10-23T00:00:00Z | CLAIM | lane=lane-1 | run=run-1\n2026-10-24T00:00:00Z | TERMINAL | lane=lane-1 | closes-CLAIM=2026-10-23T00:00:00Z\n"
    start_run(tmp_path, root, receipt, "2026-10-23T00:00:00Z")
    return root, tree, ctx, receipt, ledger


def test_archives_report_result_receipt_before_deleting(run):
    root, tree, ctx, receipt, ledger = run
    result = retain_run(root, receipt, ledger, delete=True)
    archive = root / "reports/lane-1/run-1"
    assert (archive / "files/runs/run-1/report.md").read_text() == "measured result"
    assert (archive / "files/runs/run-1.ctx/result.txt").read_text() == "done"
    assert json.loads((archive / "receipt.json").read_text())["final"] is True
    assert not tree.exists()
    assert ctx.exists()
    assert result["removed"] == ["run-1"]


@pytest.mark.parametrize(
    "change",
    [
        "running",
        "not-final",
        "missing-report",
        "live-claim",
        "no-ledger",
        "no-claim",
        "wrong-terminal",
        "unsafe-id",
        "wrong-run",
    ],
)
def test_uncertainty_preserves_both_trees(run, change):
    root, tree, ctx, receipt, ledger = run
    if change == "running":
        receipt["status"] = "running"
    if change == "not-final":
        receipt["final"] = False
    if change == "missing-report":
        receipt["report"] = str(tree / "missing.md")
    if change == "live-claim":
        ledger += "2026-10-25T00:00:00Z | CLAIM | lane=lane-1 | run=run-2\n"
    if change == "no-ledger":
        ledger = ""
    if change == "no-claim":
        ledger = ledger.splitlines()[1]
    if change == "wrong-terminal":
        ledger = ledger.replace("closes-CLAIM=2026-10-23", "closes-CLAIM=2026-10-22")
    if change == "unsafe-id":
        receipt["run_id"] = "../outside"
    if change == "wrong-run":
        receipt["run_id"] = "run-2"
    with pytest.raises((ValueError, OSError)):
        retain_run(root, receipt, ledger, delete=True)
    assert tree.exists()
    assert ctx.exists()


def test_git_tree_is_kept_even_with_final_receipt(run):
    root, tree, ctx, receipt, ledger = run
    (tree / ".git").write_text("gitdir: elsewhere")
    result = retain_run(root, receipt, ledger, delete=True)
    assert tree.exists()
    assert ctx.exists()
    assert result["removed"] == []


def test_symlink_cannot_escape_lab_root(run, tmp_path):
    root, tree, ctx, receipt, ledger = run
    outside = tmp_path / "outside"
    outside.write_text("private")
    (tree / "report.md").unlink()
    (tree / "report.md").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        retain_run(root, receipt, ledger, delete=True)
    assert outside.read_text() == "private"
    assert tree.exists()
    assert ctx.exists()


def test_archive_only_never_removes_work(run):
    root, tree, ctx, receipt, ledger = run
    assert retain_run(root, receipt, ledger)["removed"] == []
    assert tree.exists()
    assert ctx.exists()


def test_copy_failure_keeps_work_and_prior_reports(run, monkeypatch):
    import shutil

    root, tree, ctx, receipt, ledger = run

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(shutil, "copy2", fail)
    with pytest.raises(OSError, match="disk full"):
        retain_run(root, receipt, ledger, delete=True)
    assert tree.exists()
    assert ctx.exists()


def _aged_archive(root: Path, lane: str, run_id: str) -> Path:
    aged = root / "reports" / lane / run_id
    aged.mkdir(parents=True)
    identity = {"lane": lane, "run_id": run_id}
    (aged / "manifest.json").write_text(
        json.dumps(
            {**identity, "retention_version": 1, "ended_at": "2020-01-01T00:00:00Z"}
        )
    )
    (aged / "receipt.json").write_text(
        json.dumps({**identity, "final": True, "status": "done"})
    )
    return aged


@pytest.mark.parametrize("lane", ["lane-1", "lane-2"])
def test_no_aged_archive_of_another_run_is_touched(run, lane):
    root, _tree, _ctx, receipt, ledger = run
    old = _aged_archive(root, lane, "run-0")
    unmanaged = root / "reports/manual"
    unmanaged.mkdir()
    (unmanaged / "notes").write_text("keep")
    result = retain_run(root, receipt, ledger, keep_days=1, delete=True)
    assert result["removed"] == ["run-1"]
    assert result["pruned"] == []
    assert (old / "manifest.json").is_file()
    assert (unmanaged / "notes").read_text() == "keep"


def test_retention_operation_resolves_from_the_packaged_contract(clone):
    import importlib
    from importlib.resources import files

    import yaml

    root, tree, ctx, receipt, ledger = clone
    contract = yaml.safe_load(
        files("omnimarket.nodes.node_remote_lane_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    route = next(
        r
        for r in contract["handler_routing"]["handlers"]
        if r["operation"] == "retain_finished_remote_run"
    )
    module, _, name = route["input_model"].rpartition(".")
    request = getattr(importlib.import_module(module), name)(
        root=str(root), receipt=receipt, ledger=ledger, delete=True
    )
    handler = getattr(
        importlib.import_module(route["handler"]["module"]), route["handler"]["name"]
    )()
    result = handler.handle(request)
    assert result.removed == ["run-1"]
    assert not tree.exists()
    assert ctx.exists()


@pytest.mark.parametrize("state", ["clean", "dirty", "unpushed", "peer-worktree"])
def test_standalone_host_payload_uses_the_tested_implementation(clone, state, tmp_path):
    import subprocess

    from omnimarket.nodes.node_remote_lane_effect.run_retention import retention_script

    root, tree, ctx, receipt, ledger = clone
    if state == "dirty":
        (tree / "report.md").write_text("local work")
    elif state == "unpushed":
        _git(
            tree,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "--allow-empty",
            "-m",
            "local",
        )
    elif state == "peer-worktree":
        _standalone_clone(tree, tmp_path)
        _git(tree, "worktree", "add", "--detach", str(tmp_path / "peer"), "HEAD")
    program = quiet_program(retention_script(str(root), receipt, ledger, delete=True))
    done = subprocess.run(
        ["/bin/sh", "-c", program],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("LANE-RETENTION ")
    result = json.loads(done.stdout.removeprefix("LANE-RETENTION "))
    if state == "clean":
        assert Path(result["archive"], "receipt.json").is_file()
        assert result["removed"] == ["run-1"]
        assert not tree.exists()
        assert ctx.exists()
    else:
        assert result["removed"] == []
        assert result["kept"]["run-1"]
        assert tree.exists()
        assert ctx.exists()


def test_dispatch_cli_replaces_recorded_launcher_import_failure(run, tmp_path):
    """The launcher cannot import Market; its dispatch process must build the payload."""
    import os
    import subprocess
    import sys

    recorded = "REMOTE-LANE-RETENTION-KEPT lane=m4-board-read-mac-2342: No module named 'omnimarket'"
    bare = subprocess.run(
        [sys.executable, "-I", "-S", "-c", "import omnimarket"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert bare.returncode == 1
    assert recorded.partition(": ")[2] in bare.stderr
    root, tree, ctx, receipt, ledger = run
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {"root": str(root), "receipt": receipt, "ledger": ledger, "delete": True}
        )
    )
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[3] / "src")}
    built = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_remote_lane_effect.run_retention",
            "--script",
            str(request),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert built.returncode == 0, built.stderr
    assert built.stdout.startswith("python3 - <<'LANE_RETENTION_PY'\n"), (
        recorded,
        built.stdout,
    )
    # Building the payload has no cleanup effect.
    assert tree.exists()
    assert ctx.exists()
    archived = subprocess.run(
        ["/bin/sh", "-c", quiet_program(built.stdout)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert archived.returncode == 0, archived.stderr
    assert archived.stdout.startswith("LANE-RETENTION ")
    assert not tree.exists()
    assert ctx.exists()


@pytest.mark.parametrize(
    "bad", [{"keep_days": True}, {"delete": "yes"}, {"unexpected": 1}]
)
def test_dispatch_cli_rejects_invalid_request_before_emitting_payload(
    run, tmp_path, bad
):
    import os
    import subprocess
    import sys

    root, tree, ctx, receipt, ledger = run
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps({"root": str(root), "receipt": receipt, "ledger": ledger, **bad})
    )
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_remote_lane_effect.run_retention",
            "--script",
            str(request),
        ],
        env={
            **os.environ,
            "PYTHONPATH": str(Path(__file__).resolve().parents[3] / "src"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode != 0
    assert not done.stdout
    assert tree.exists()
    assert ctx.exists()


@pytest.fixture
def symlinked(tmp_path: Path):
    """The recorded host layout: $HOME/lab-run is a symlink to /data/lab-run.

    One ended lane (final receipt, CLAIM closed by a TERMINAL) and one live lane
    (CLAIM only) share the real root. The launcher addresses both through the link.
    """
    real = tmp_path / "data/lab-run"
    link = tmp_path / "home/lab-run"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    trees: dict[str, tuple[Path, Path]] = {}
    for run, lane in (("rlane-ended-aaa111", "ended"), ("rlane-live-bbb222", "live")):
        tree, ctx = real / "runs" / run, real / "runs" / (run + ".ctx")
        ctx.mkdir(parents=True)
        (ctx / "result.txt").write_text("done")
        trees[run] = (tree, ctx)
        started = start_run(
            tmp_path,
            real,
            {"run_id": run, "lane": lane},
            "2026-11-02T00:00:00Z" if lane == "ended" else "2026-11-02T00:30:00Z",
        )
        if lane == "ended":
            ended = started
    (trees["rlane-live-bbb222"][0] / "work.txt").write_text("scratch")
    receipt = {
        **ended,
        "final": True,
        "status": "done",
        "ended_at": "2026-11-02T01:00:00Z",
        "report": str(link / "runs/rlane-ended-aaa111.ctx/result.txt"),
        "result": "LANE_RESULT outcome=done",
    }
    ledger = (
        "2026-11-02T00:00:00Z | CLAIM | lane=ended | run=rlane-ended-aaa111\n"
        "2026-11-02T00:30:00Z | CLAIM | lane=live | run=rlane-live-bbb222\n"
        "2026-11-02T01:00:00Z | TERMINAL | lane=ended | closes-CLAIM=2026-11-02T00:00:00Z\n"
    )
    return real, link, trees, receipt, ledger


def test_symlinked_lab_root_removes_ended_lane_and_keeps_live_lane(symlinked):
    real, link, trees, receipt, ledger = symlinked
    result = retain_run(link, receipt, ledger, delete=True)
    ended_tree, ended_ctx = trees["rlane-ended-aaa111"]
    live_tree, live_ctx = trees["rlane-live-bbb222"]
    assert result["removed"] == ["rlane-ended-aaa111"]
    assert not ended_tree.exists()
    assert ended_ctx.exists()
    assert (live_tree / "work.txt").read_text() == "scratch"
    assert (live_ctx / "result.txt").read_text() == "done"
    archive = real / "reports/ended/rlane-ended-aaa111"
    assert result["archive"] == str(archive)
    assert (
        archive / "files/runs/rlane-ended-aaa111.ctx/result.txt"
    ).read_text() == "done"


def test_symlinked_lab_root_still_refuses_a_live_lane(symlinked):
    _real, link, trees, receipt, ledger = symlinked
    live = {**receipt, "run_id": "rlane-live-bbb222", "lane": "live"}
    live.pop("report")
    with pytest.raises(ValueError, match="ownership"):
        retain_run(link, live, ledger, delete=True)
    for tree, ctx in trees.values():
        assert tree.exists()
        assert ctx.exists()


def test_symlinked_lab_root_standalone_payload(symlinked):
    import subprocess

    from omnimarket.nodes.node_remote_lane_effect.run_retention import retention_script

    _real, link, trees, receipt, ledger = symlinked
    done = subprocess.run(
        [
            "/bin/sh",
            "-c",
            quiet_program(retention_script(str(link), receipt, ledger, delete=True)),
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.startswith("LANE-RETENTION ")
    assert not trees["rlane-ended-aaa111"][0].exists()
    assert trees["rlane-live-bbb222"][0].exists()


def test_symlink_inside_the_tree_is_still_refused_through_a_symlinked_root(
    symlinked, tmp_path
):
    _real, link, trees, receipt, ledger = symlinked
    outside = tmp_path / "outside"
    outside.write_text("private")
    ctx = trees["rlane-ended-aaa111"][1]
    (ctx / "result.txt").unlink()
    (ctx / "result.txt").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        retain_run(link, receipt, ledger, delete=True)
    assert outside.read_text() == "private"
    assert trees["rlane-ended-aaa111"][0].exists()


def test_symlinked_run_directory_inside_the_root_is_still_refused(symlinked, tmp_path):
    _real, link, trees, receipt, ledger = symlinked
    tree, ctx = trees["rlane-ended-aaa111"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "keep").write_text("keep")
    ctx.rename(elsewhere / "ctx")
    ctx.symlink_to(elsewhere / "ctx")
    with pytest.raises(ValueError, match="symlink"):
        retain_run(link, receipt, ledger, delete=True)
    assert (elsewhere / "ctx/result.txt").exists()
    assert tree.exists()


@pytest.mark.parametrize("target", ["data/other", "data/missing"])
def test_symlink_to_a_directory_not_named_lab_run_is_refused(
    symlinked, tmp_path, target
):
    _real, link, trees, receipt, ledger = symlinked
    link.unlink()
    destination = tmp_path / target
    if target.endswith("other"):
        (destination / "runs").mkdir(parents=True)
    link.symlink_to(destination)
    with pytest.raises(ValueError, match="lab-run"):
        retain_run(link, receipt, ledger, delete=True)
    assert all(t.exists() and c.exists() for t, c in trees.values())


def test_symlinked_parent_of_the_lab_root_resolves(symlinked, tmp_path):
    real, _link, trees, receipt, ledger = symlinked
    parent_link = tmp_path / "mnt"
    parent_link.symlink_to(real.parent)
    receipt = {
        **receipt,
        "report": str(parent_link / "lab-run/runs/rlane-ended-aaa111.ctx/result.txt"),
    }
    result = retain_run(parent_link / "lab-run", receipt, ledger, delete=True)
    assert result["removed"] == ["rlane-ended-aaa111"]
    assert trees["rlane-live-bbb222"][0].exists()


# Every receipt status onex_remote_lane.py can write for a lane that was placed.
# True: reaches retention (the engine ran or was set up, the run is over, its trees
# are the lane's own). False: kept, with the reason the closeout cannot or must not
# retain it. A status the launcher writes before the engine starts never reaches
# retain_remote at all (it returns when engine_started is false), so these are kept
# for that reason and not judged by _FINAL.
_STATUS_TABLE: dict[str, tuple[bool, str]] = {
    "done": (True, "the engine ended with a result"),
    "failed": (True, "the engine ended with an unstarted-lane failure"),
    "lane-error": (True, "the engine ended with an error result"),
    "no-result": (True, "the engine ended with no result event"),
    "lane-timeout": (True, "the deadline ended the engine"),
    "crashed": (True, "the launcher caught an exit; the engine is not running"),
    "remote-failed": (True, "the remote step failed; no engine is running"),
    "interrupted": (True, "the launcher was interrupted; the guard ends the engine"),
    "timeout": (True, "the run timed out"),
    "host-limited": (True, "the host refused the lane for its limit"),
    "rejected-no-delegation": (
        True,
        "closed by the launcher without a delegation line",
    ),
    "guard-runtime-max": (True, "the lane guard ended the engine at its runtime limit"),
    "guard-memory-max": (True, "the lane guard ended the engine at its memory limit"),
    "glm-usage-limit": (True, "the engine stopped on the GLM usage limit"),
    "codex-usage-limit": (True, "the engine stopped on the Codex usage limit"),
    "host-auth-expired": (True, "the engine stopped on an expired host login"),
    "landing-failed": (True, "the engine ended; its landing artifact was lost"),
    "glm-key-missing": (True, "the engine never started; the tree holds no work"),
    "codex-missing": (True, "the engine never started; the tree holds no work"),
    "codex-not-logged-in": (True, "the engine never started; the tree holds no work"),
    "codex-sandbox-unavailable": (
        True,
        "the engine never started; the tree holds no work",
    ),
    "kb-absent": (True, "the engine never started; the tree holds no work"),
    "capability-unavailable": (
        True,
        "the engine never started; the tree holds no work",
    ),
    "running": (False, "the receipt is still open"),
    "code-edit-rejected": (False, "code-edit lanes keep their draft tree"),
    "code-edit-failed": (False, "code-edit lanes keep their draft tree"),
    "cloud-no-pr": (False, "cloud lane: no host run tree to retain"),
    "pr-opened": (False, "cloud lane: no host run tree to retain"),
    "no-host": (False, "never placed: no host run tree"),
    "usage": (False, "refused before placement: no host run tree"),
    "setup-failed": (False, "engine never started: retain_remote returns first"),
    "hook-parse-refused": (False, "engine never started: retain_remote returns first"),
    "claim-refused": (False, "engine never started: retain_remote returns first"),
    "claim-mirror-failed": (False, "engine never started: retain_remote returns first"),
    "ledger-refused": (False, "engine never started: retain_remote returns first"),
    "ledger-snapshot-failed": (
        False,
        "engine never started: retain_remote returns first",
    ),
    "pr-head-fetch-failed": (
        False,
        "engine never started: retain_remote returns first",
    ),
    "pr-head-stage-failed": (
        False,
        "engine never started: retain_remote returns first",
    ),
    "plugins-unresolved": (False, "engine never started: retain_remote returns first"),
    "brief-changed": (False, "refused before placement: no host run tree"),
    "ticket-text-refused": (False, "refused before placement: no host run tree"),
    "timeout-refused": (False, "refused before placement: no host run tree"),
    "prerequisite-unavailable": (False, "refused before placement: no host run tree"),
}


@pytest.mark.parametrize("status", sorted(_STATUS_TABLE))
def test_every_launcher_status_reaches_retention_or_is_kept_with_a_reason(
    symlinked, status
):
    _real, link, trees, receipt, ledger = symlinked
    reaches, reason = _STATUS_TABLE[status]
    assert reason
    assert (status in _FINAL) is reaches
    receipt = {**receipt, "status": status}
    if reaches:
        result = retain_run(link, receipt, ledger, delete=True)
        assert result["removed"] == ["rlane-ended-aaa111"]
    else:
        with pytest.raises(ValueError, match="not final"):
            retain_run(link, receipt, ledger, delete=True)
        assert trees["rlane-ended-aaa111"][0].exists()
    assert trees["rlane-live-bbb222"][0].exists()


@pytest.mark.parametrize("name", ["result.json", "result.txt", "report.md"])
def test_unreferenced_result_file_under_run_tree_is_archived(run, name):
    root, tree, _ctx, receipt, ledger = run
    ignore(tree, "out/")
    nested = tree / "out"
    nested.mkdir()
    (nested / name).write_text("kept")
    retain_run(root, receipt, ledger, delete=True)
    archive = root / "reports/lane-1/run-1"
    assert (archive / "files/runs/run-1/out" / name).read_text() == "kept"
    assert not tree.exists()


def test_unreferenced_result_file_under_context_subfolder_is_archived(run):
    root, _tree, ctx, receipt, ledger = run
    (ctx / "scratch").mkdir()
    (ctx / "scratch" / "result.json").write_text("kept")
    retain_run(root, receipt, ledger, delete=True)
    archive = root / "reports/lane-1/run-1"
    assert (archive / "files/runs/run-1.ctx/scratch/result.json").read_text() == "kept"
