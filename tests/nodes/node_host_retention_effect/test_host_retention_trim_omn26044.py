# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Seam: a finished lane run keeps its result files and drops its git copy and ledger snapshot (OMN-26044).

A run is two folders, ``<run>`` (a git worktree) and ``<run>.ctx`` (output, exit code, prompt, and a copy of the work ledger).
The operator's ruling lets a finished run lose the git copy and the ledger snapshot, never the folders themselves. A run is left
whole when it is live, too new, open on the ledger, or its copy holds a change or commit found on no remote. Every git repository
here is a real one; every other port is a fake.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import ValidationError

from omnimarket.nodes.node_host_retention_effect.handlers import (
    handler_host_retention,
    host_retention_trim,
)
from omnimarket.nodes.node_host_retention_effect.handlers.host_retention_ports import (
    LaneLedgerState,
    ProcessReferences,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelAgeClass,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    DAY,
    NOW,
    FakeClosure,
    age,
    loader_fields,
    make_ports,
    run,
)

pytestmark = pytest.mark.unit

CONSENT = "RULING 2026-12-16T17:13:06Z"


def trim_class(root: Path, *, keep_days: float = 2, **rule: Any) -> dict[str, Any]:
    return {
        "name": "lane-run-trim",
        "kind": "lane_results",
        "root": str(root),
        "keep_days": keep_days,
        "trim": {
            "consent": CONSENT,
            "context_suffix": ".ctx",
            "prompt_file": "prompt.txt",
            "finished_markers": ["run.rc", "engine.json"],
            "context_drop_names": ["ledger", "pr-watcher-state.json"],
            "copy_keep_names": [".onex_state"],
            "max_runs_per_pass": 50,
            "lane_pattern": "(?:rlane-)?(?P<lane>.+)-[0-9a-f]{6}",
            "loader": loader_fields(),
            **rule,
        },
    }


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=cwd,
        env=scrub_git_location_env(os.environ),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone of a local origin with one pushed commit."""
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(origin))
    work = tmp_path / "clone"
    git(tmp_path, "clone", str(origin), str(work))
    (work / "code.py").write_text("x = 1\n")
    (work / ".gitignore").write_text(".onex_state/\n")
    git(work, "add", "-A")
    git(work, "commit", "-m", "one")
    git(work, "push", "origin", "HEAD:main")
    git(work, "fetch", "origin")
    return work


def lane_run(root: Path, clone: Path, run_id: str, *, days: float = 5) -> Path:
    copy = root / run_id
    root.mkdir(exist_ok=True)
    git(clone, "worktree", "add", "--detach", str(copy), "origin/main")
    (copy / ".onex_state").mkdir()
    (copy / ".onex_state" / "receipt.json").write_text("{}")
    ctx = root / f"{run_id}.ctx"
    (ctx / "ledger" / "archive").mkdir(parents=True)
    (ctx / "ledger" / "mirror.md").write_text("row\n" * 100)
    (ctx / "ledger" / "mirror.md").chmod(0o444)
    (ctx / "pr-watcher-state.json").write_text("{}")
    for name in ("run.out", "run.rc", "prompt.txt", "ledger-outbox.rows", "notes.md"):
        (ctx / name).write_text("0")
    age(copy, days)
    age(ctx, days)
    return copy


def pass_over(tmp_path: Path, root: Path, *, ports: Any = None, **kwargs: Any) -> Any:
    fields = kwargs.pop("fields", None) or trim_class(root)
    return run(
        tmp_path,
        {"age_classes": [fields]},
        ports=ports or make_ports(),
        **kwargs,
    )


def reasons(result: Any) -> dict[str, str]:
    return {Path(k.path).name: k.reason for k in result.kept}


def assert_whole(root: Path, run_id: str) -> None:
    assert (root / run_id / "code.py").exists()
    assert (root / f"{run_id}.ctx" / "ledger" / "mirror.md").exists()


RUN = "rlane-lane-a-0a1b2c"


@pytest.fixture(autouse=True)
def fresh_ctime(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test cannot set a ctime, so the trim reads the modification time alone here."""
    from omnimarket.nodes.node_host_retention_effect.handlers import (
        host_retention_trim,
    )

    monkeypatch.setattr(host_retention_trim, "changed_at", lambda info: info.st_mtime)


def test_a_finished_pushed_run_keeps_its_results_and_drops_copy_and_snapshot(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    head = git(copy, "rev-parse", "HEAD")

    result = pass_over(tmp_path, root)

    assert result.status == "ok", (result.errors, result.refusals)
    assert copy.is_dir()
    assert sorted(p.name for p in copy.iterdir()) == [".onex_state"]
    ctx = root / f"{RUN}.ctx"
    assert sorted(p.name for p in ctx.iterdir()) == [
        "ledger-outbox.rows",
        "notes.md",
        "prompt.txt",
        "run.out",
        "run.rc",
        "trimmed.json",
    ]
    assert (ctx / "trimmed.json").stat().st_mode & 0o077 == 0
    record = json.loads((ctx / "trimmed.json").read_text())
    assert record["head"] == head
    assert record["consent"] == CONSENT
    assert result.totals[0].removed_count == 2
    # A second pass finds nothing left to do.
    again = pass_over(tmp_path, root)
    assert again.items == ()


def test_a_dry_run_lists_both_folders_and_removes_nothing(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)

    result = pass_over(tmp_path, root, dry_run=True)

    assert sorted(Path(i.path).name for i in result.items) == [RUN, f"{RUN}.ctx"]
    assert {i.action for i in result.items} == {"trim"}
    assert_whole(root, RUN)


def test_an_uncommitted_change_keeps_the_whole_run(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    (copy / "new.py").write_text("y = 2\n")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "uncommitted_changes"
    assert_whole(root, RUN)


def test_a_commit_on_no_remote_keeps_the_whole_run(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    (copy / "code.py").write_text("x = 2\n")
    git(copy, "commit", "-am", "local only")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "unpushed_commit"
    assert_whole(root, RUN)


def test_a_clone_made_inside_the_copy_keeps_the_whole_run(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    git(copy / ".onex_state", "init", "inner")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "nested_git"
    assert_whole(root, RUN)


def test_a_young_run_is_kept(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN, days=1.5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "too_new"
    assert_whole(root, RUN)


def test_a_run_with_no_end_marker_is_kept(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)
    (root / f"{RUN}.ctx" / "run.rc").unlink()
    age(root / f"{RUN}.ctx", 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "not_finished"
    assert_whole(root, RUN)


def test_a_lane_with_an_open_claim_is_kept(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)
    closure = FakeClosure({"lane-a": LaneLedgerState(claim=NOW - DAY, terminal=None)})

    result = pass_over(tmp_path, root, ports=make_ports(closure=closure))

    assert reasons(result)[RUN] == "lane_open"
    assert_whole(root, RUN)


def test_an_unreadable_ledger_removes_nothing(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)

    result = pass_over(tmp_path, root, ports=make_ports(closure=FakeClosure(None)))

    assert any("ledger unreadable" in error for error in result.errors)
    assert_whole(root, RUN)


def test_a_run_a_live_process_holds_is_kept(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)

    result = pass_over(tmp_path, root, refs=ProcessReferences(blobs=[str(copy)]))

    assert reasons(result)[RUN] == "held_by_process"
    assert_whole(root, RUN)


def test_the_batch_bound_stops_the_pass_at_that_many_runs(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN, days=9)
    lane_run(root, clone, "rlane-lane-b-0a1b2c", days=5)

    result = pass_over(tmp_path, root, fields=trim_class(root, max_runs_per_pass=1))

    assert reasons(result)["rlane-lane-b-0a1b2c"] == "batch_limit"
    assert not (root / RUN / "code.py").exists()
    assert_whole(root, "rlane-lane-b-0a1b2c")


def test_a_window_under_two_days_is_refused(tmp_path: Path, clone: Path) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)

    result = pass_over(tmp_path, root, fields=trim_class(root, keep_days=1))

    assert result.status == "refused"
    assert_whole(root, RUN)


def test_a_name_the_contract_does_not_allow_to_drop_is_refused(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)

    result = pass_over(
        tmp_path,
        root,
        fields=trim_class(root, context_drop_names=["ledger", "run.out"]),
    )

    assert result.status == "refused"
    assert_whole(root, RUN)


def test_a_trim_class_may_not_also_delete_plain_or_archive() -> None:
    fields = trim_class(Path("/x/runs"))
    ModelAgeClass.model_validate(fields)
    for extra in ({"plain_delete_consent": CONSENT}, {"archive": True}):
        with pytest.raises(ValidationError):
            ModelAgeClass.model_validate({**fields, **extra})


def test_a_clone_with_a_commit_on_a_side_branch_keeps_the_whole_run(
    tmp_path: Path, clone: Path
) -> None:
    """A copy that is its own clone holds its branches nowhere else."""
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    git(clone, "worktree", "remove", "--force", str(copy))
    git(tmp_path, "clone", str(tmp_path / "origin.git"), str(copy))
    git(copy, "checkout", "-b", "side")
    (copy / "code.py").write_text("x = 3\n")
    git(copy, "commit", "-am", "only here")
    git(copy, "checkout", "main")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "unpushed_commit"
    assert_whole(root, RUN)


def own_clone_run(tmp_path: Path, root: Path, clone: Path) -> Path:
    """A finished run whose copy is a clone of its own, so its .git holds everything."""
    copy = lane_run(root, clone, RUN)
    git(clone, "worktree", "remove", "--force", str(copy))
    git(tmp_path, "clone", str(tmp_path / "origin.git"), str(copy))
    age(copy, 5)
    return copy


def test_a_commit_only_a_tag_holds_keeps_the_whole_run(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    copy = own_clone_run(tmp_path, root, clone)
    git(copy, "checkout", "-b", "side")
    (copy / "code.py").write_text("tagged = 4\n")
    git(copy, "commit", "-am", "tagged only")
    git(copy, "tag", "keep")
    git(copy, "checkout", "main")
    git(copy, "branch", "-D", "side")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "unpushed_commit"
    assert_whole(root, RUN)


@pytest.mark.parametrize("own_clone", [False, True])
def test_a_commit_left_behind_on_a_detached_head_keeps_the_whole_run(
    tmp_path: Path, clone: Path, own_clone: bool
) -> None:
    root = tmp_path / "runs"
    copy = (
        own_clone_run(tmp_path, root, clone)
        if own_clone
        else lane_run(root, clone, RUN)
    )
    git(copy, "checkout", "--detach")
    (copy / "code.py").write_text("x = 5\n")
    git(copy, "commit", "-am", "left behind")
    git(copy, "checkout", "--detach", "origin/main")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "unpushed_commit"
    assert_whole(root, RUN)


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_change_git_status_is_told_to_hide_keeps_the_whole_run(
    tmp_path: Path, clone: Path, flag: str
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    git(copy, "update-index", flag, "code.py")
    (copy / "code.py").write_text("x = 6\n")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "uncommitted_changes"
    assert (copy / "code.py").read_text() == "x = 6\n"
    assert_whole(root, RUN)


def test_a_bare_repository_in_an_ignored_folder_keeps_the_whole_run(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    (clone / ".git" / "info").mkdir(exist_ok=True)
    (clone / ".git" / "info" / "exclude").write_text("scratch/\n")
    (copy / "scratch").mkdir()
    git(copy / "scratch", "init", "--bare", "kept.git")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "nested_git"
    assert (copy / "scratch" / "kept.git" / "HEAD").exists()
    assert_whole(root, RUN)


def test_a_record_name_that_links_out_of_the_run_is_never_written_through(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)
    outside = tmp_path / "outside.txt"
    outside.write_text("mine\n")
    (root / f"{RUN}.ctx" / "trimmed.json").symlink_to(outside)
    age(root / f"{RUN}.ctx", 5)

    result = pass_over(tmp_path, root)

    assert outside.read_text() == "mine\n"
    assert result.errors
    assert_whole(root, RUN)


def test_links_leading_out_of_the_run_are_removed_as_links_only(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    ctx = root / f"{RUN}.ctx"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "data").write_text("mine\n")
    (ctx / "ledger" / "out").symlink_to(outside)
    (ctx / "pr-watcher-state.json").unlink()
    (ctx / "pr-watcher-state.json").symlink_to(outside / "data")
    (copy / ".onex_state" / "out").symlink_to(outside)
    (clone / ".git" / "info").mkdir(exist_ok=True)
    (clone / ".git" / "info" / "exclude").write_text("linked\n")
    (copy / "linked").symlink_to(outside)
    age(copy, 5)
    age(ctx, 5)

    result = pass_over(tmp_path, root)

    assert result.status == "ok", (result.errors, result.refusals)
    assert not (ctx / "ledger").exists()
    assert not (copy / "linked").is_symlink()
    assert (outside / "data").read_text() == "mine\n"


@pytest.mark.parametrize("linked", [RUN, f"{RUN}.ctx"])
def test_a_run_folder_that_is_a_link_out_is_not_followed(
    tmp_path: Path, clone: Path, linked: str
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)
    outside = tmp_path / "moved"
    (root / linked).rename(outside)
    (root / linked).symlink_to(outside)
    before = sorted(str(p) for p in outside.rglob("*"))

    pass_over(tmp_path, root)

    after = sorted(str(p) for p in outside.rglob("*"))
    # The record is written into the context folder only when that folder is the run's own.
    assert after == before


def test_a_clone_of_its_own_with_a_worktree_elsewhere_keeps_the_whole_run(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    copy = own_clone_run(tmp_path, root, clone)
    elsewhere = tmp_path / "elsewhere"
    git(copy, "worktree", "add", "-b", "other", str(elsewhere), "origin/main")
    (elsewhere / "code.py").write_text("x = 7\n")
    age(copy, 5)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "linked_worktrees"
    assert_whole(root, RUN)
    assert git(elsewhere, "rev-parse", "--abbrev-ref", "HEAD") == "other"


def test_a_record_name_hard_linked_to_a_file_outside_the_run_is_not_written_through(
    tmp_path: Path, clone: Path
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)
    outside = tmp_path / "outside.txt"
    outside.write_text("mine\n")
    os.link(outside, root / f"{RUN}.ctx" / "trimmed.json")
    age(root / f"{RUN}.ctx", 5)

    result = pass_over(tmp_path, root)

    assert outside.read_text() == "mine\n"
    assert result.errors
    assert_whole(root, RUN)


def during(
    monkeypatch: pytest.MonkeyPatch, name: str, change: Callable[[], None]
) -> None:
    """Run ``change`` once, at the handler's first call of ``name``: after the survey, before or as the trim removes."""
    real = getattr(handler_host_retention, name)
    pending = [change]

    def step(*args: Any, **kwargs: Any) -> Any:
        if pending:
            pending.pop()()
        return real(*args, **kwargs)

    monkeypatch.setattr(handler_host_retention, name, step)


def outside_tree(tmp_path: Path) -> Path:
    """A folder outside the run holding the names a trim removes."""
    outside = tmp_path / "outside"
    (outside / "ledger").mkdir(parents=True)
    (outside / "ledger" / "mirror.md").write_text("mine\n")
    (outside / ".gitignore").write_text("mine\n")
    (outside / "code.py").write_text("mine\n")
    (outside / "pr-watcher-state.json").write_text("mine\n")
    return outside


def contents(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


# tree_bytes is the size read between the survey and the removal; _remove is the removal itself.
@pytest.mark.parametrize("step", ["tree_bytes", "_remove"])
@pytest.mark.parametrize("swapped", [RUN, f"{RUN}.ctx"])
def test_a_run_folder_swapped_for_a_link_after_the_survey_removes_nothing_outside(
    tmp_path: Path,
    clone: Path,
    monkeypatch: pytest.MonkeyPatch,
    swapped: str,
    step: str,
) -> None:
    root = tmp_path / "runs"
    lane_run(root, clone, RUN)
    outside = outside_tree(tmp_path)
    before = contents(outside)

    def swap() -> None:
        (root / swapped).rename(tmp_path / "moved")
        (root / swapped).symlink_to(outside)

    during(monkeypatch, step, swap)

    pass_over(tmp_path, root)

    assert contents(outside) == before


def test_a_file_changed_after_the_survey_keeps_the_whole_run(
    tmp_path: Path, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)

    def edit() -> None:
        (copy / "code.py").write_text("x = 8\n")
        os.utime(copy / "code.py", (NOW, NOW))

    during(monkeypatch, "tree_bytes", edit)

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "changed_under_pass"
    assert result.items == ()
    assert_whole(root, RUN)


def test_a_commit_made_after_the_survey_keeps_the_whole_run(
    tmp_path: Path, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A commit that edits no file of the copy: only git itself shows it."""
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    during(
        monkeypatch,
        "tree_bytes",
        lambda: git(copy, "commit", "--allow-empty", "-m", "late"),
    )

    result = pass_over(tmp_path, root)

    assert reasons(result)[RUN] == "changed_under_pass"
    assert_whole(root, RUN)


def test_a_process_that_starts_after_the_survey_keeps_the_whole_run(
    tmp_path: Path, clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "runs"
    copy = lane_run(root, clone, RUN)
    refs = ProcessReferences(blobs=[])
    during(monkeypatch, "tree_bytes", lambda: refs.blobs.append(str(copy)))

    result = pass_over(tmp_path, root, refs=refs)

    assert reasons(result)[RUN] == "held_by_process"
    assert_whole(root, RUN)


# The trim refuses a swapped parent: every folder on the way to a run, not the run's own name alone (AC17).
# Only folders under tmp_path can be renamed here; the levels above it are opened by the same walk.
NESTED = Path("outer") / "inner" / "runs"
LEVELS = [
    Path("outer"),
    Path("outer") / "inner",
    NESTED,
    NESTED / RUN,
    NESTED / f"{RUN}.ctx",
]


def swap_in_twin(tmp_path: Path, level: Path, made: list[str]) -> Callable[[], None]:
    """Move the folder at ``level`` away and put a link to a twin holding the same names in its place."""

    def swap() -> None:
        shutil.copytree(tmp_path / level, tmp_path / "twin", symlinks=True)
        made.extend(contents(tmp_path / "twin"))
        (tmp_path / level).rename(tmp_path / "moved")
        (tmp_path / level).symlink_to(tmp_path / "twin")

    return swap


@pytest.mark.parametrize("step", ["tree_bytes", "_remove"])
@pytest.mark.parametrize("level", LEVELS, ids=str)
def test_trim_refuses_a_swapped_parent(
    tmp_path: Path,
    clone: Path,
    monkeypatch: pytest.MonkeyPatch,
    level: Path,
    step: str,
) -> None:
    root = tmp_path / NESTED
    root.parent.mkdir(parents=True)
    lane_run(root, clone, RUN)
    original = contents(tmp_path / level)
    twin: list[str] = []
    during(monkeypatch, step, swap_in_twin(tmp_path, level, twin))

    result = pass_over(tmp_path, root)

    assert twin
    assert contents(tmp_path / "twin") == twin
    # Swapped before any removal: the run that was moved away is left whole too.
    if step == "tree_bytes":
        assert contents(tmp_path / "moved") == original
        assert result.items == ()


# A swap that is put back before the last name check must not let the twin answer for the real run (AC18).
@pytest.mark.parametrize("swap_at", ["_survey", "tree_bytes"])
@pytest.mark.parametrize("level", LEVELS, ids=str)
def test_trim_refuses_a_swapped_parent_put_back_over_an_edit(
    tmp_path: Path,
    clone: Path,
    monkeypatch: pytest.MonkeyPatch,
    level: Path,
    swap_at: str,
) -> None:
    root = tmp_path / NESTED
    root.parent.mkdir(parents=True)
    copy = lane_run(root, clone, RUN)
    twin: list[str] = []
    swapped: list[bool] = []
    restored: list[bool] = []
    swap = swap_in_twin(tmp_path, level, twin)

    def edit_and_swap() -> None:
        shutil.copytree(tmp_path / level, tmp_path / "before", symlinks=True)
        # Edited after the twin was taken, and dated old, so only reading this folder shows it.
        (copy / "code.py").write_text("x = 8\n")
        os.utime(copy / "code.py", (NOW - 5 * DAY, NOW - 5 * DAY))
        swap()
        shutil.rmtree(tmp_path / "twin")
        (tmp_path / "before").rename(tmp_path / "twin")
        swapped.append(True)

    real_named = host_retention_trim._still_named

    def put_back() -> None:
        if swapped and not restored:
            (tmp_path / level).unlink()
            (tmp_path / "moved").rename(tmp_path / level)
            restored.append(True)

    def named(*args: Any) -> bool:
        put_back()
        return real_named(*args)

    target = host_retention_trim if swap_at == "_survey" else handler_host_retention
    real = getattr(target, swap_at)

    def step(*args: Any, **kwargs: Any) -> Any:
        if not swapped:
            edit_and_swap()
        return real(*args, **kwargs)

    monkeypatch.setattr(target, swap_at, step)
    monkeypatch.setattr(host_retention_trim, "_still_named", named)

    result = pass_over(tmp_path, root)

    assert swapped
    # A judgment that refuses the run never reaches the name check, so put the folder back here.
    put_back()
    assert result.items == ()
    assert (copy / "code.py").read_text() == "x = 8\n"
    assert_whole(root, RUN)
    assert contents(tmp_path / "twin") == twin
