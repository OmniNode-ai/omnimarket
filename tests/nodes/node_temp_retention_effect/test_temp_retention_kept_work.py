# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A temp pass never lists a folder that holds own work, that the keep list names, or that is in use.

Every repository below is a real git repository; nothing about git is faked. All names are fixture data.
"""

from __future__ import annotations

import os
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_temp_retention_effect.handlers.handler_temp_retention import (
    NODE_DIR,
    HandlerTempRetention,
    ProcessReferences,
    git_work_reason,
    keep_path_reason,
    keep_word_reason,
    load_bounds,
    load_overlay,
    name_class,
    read_git_work,
    run_pass,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention import (
    ModelKeepList,
    ModelRetentionPass,
    ModelRetentionWindows,
    ModelTempRetentionHost,
    ModelTempRoot,
)
from omnimarket.nodes.node_temp_retention_effect.models.model_temp_retention_request import (
    ModelTempRetentionRequest,
)

pytestmark = pytest.mark.unit

HOUR = 3600.0
# The pass runs a day after the fixtures are written, so every fixture is past the 12 hour window.
LATER = 24 * HOUR


def git(where: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(where), "-c", "init.defaultBranch=main", *args],
        # A whole replacement environment: no inherited git variable or host configuration reaches the fixture.
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": str(where),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_SYSTEM": "/dev/null",
            "GIT_AUTHOR_NAME": "a",
            "GIT_AUTHOR_EMAIL": "a@example.invalid",
            "GIT_COMMITTER_NAME": "a",
            "GIT_COMMITTER_EMAIL": "a@example.invalid",
        },
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    made = tmp_path / "tmp"
    made.mkdir()
    return made


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    """A bare repository outside the temp root, holding one commit on ``main``."""
    bare = tmp_path / "remote.git"
    bare.mkdir()
    git(bare, "init", "--bare")
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init")
    (seed / "kept.txt").write_text("one\n")
    git(seed, "add", ".")
    git(seed, "commit", "-m", "one")
    git(seed, "push", str(bare), "main")
    return bare


def clone(remote: Path, where: Path, *, shared: bool = False) -> Path:
    where.parent.mkdir(parents=True, exist_ok=True)
    mode = "--shared" if shared else "--no-hardlinks"
    git(where.parent, "clone", mode, str(remote), str(where))
    return where


def commit(repository: Path, name: str) -> None:
    (repository / name).write_text("more\n")
    git(repository, "add", name)
    git(repository, "commit", "-m", name)


def row(root: Path) -> ModelTempRetentionHost:
    return ModelTempRetentionHost(
        name="pool-a",
        scheduler="systemd-user",
        windows=ModelRetentionWindows(
            retain_hours=12, pressure_percent=80, pressure_retain_hours=2
        ),
        temp_roots=(ModelTempRoot(path=str(root)),),
    )


def run(
    root: Path,
    *,
    keep: ModelKeepList | None = None,
    dry_run: bool = True,
    references: Callable[[], ProcessReferences | None] | None = None,
) -> ModelRetentionPass:
    return run_pass(
        row(root),
        load_bounds(),
        now=time.time() + LATER,
        uid=os.getuid(),
        dry_run=dry_run,
        references=references or ProcessReferences,
        used_percent=lambda _path: 10.0,
        keep=keep,
    )


def reasons(result: ModelRetentionPass) -> dict[str, str]:
    return {Path(e.path).name: e.reason for e in result.kept_named}


# ------------------------------------------------------------------------------------------- git work


def test_a_clean_pushed_clone_is_listed(root: Path, remote: Path) -> None:
    clone(remote, root / "done" / "repo")

    result = run(root)

    assert result.removed == (str(root / "done"),)
    assert result.kept_named == ()


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("borrower_name", ["a-borrower", "z-borrower"])
def test_shared_clone_keeps_both_stores_in_either_order(
    root: Path, remote: Path, borrower_name: str, dry_run: bool
) -> None:
    source = clone(remote, root / "source" / "repo")
    borrower = clone(source, root / borrower_name, shared=True)
    clone(remote, root / "done")
    assert git(borrower, "show", "HEAD:kept.txt") == "one"
    assert git(source, "status", "--porcelain") == ""
    assert git(borrower, "status", "--porcelain") == ""

    result = run(root, dry_run=dry_run)

    assert result.removed == (str(root / "done"),)
    assert (root / "done").exists() is dry_run
    assert "shared" in reasons(result)["source"]
    assert "shared" in reasons(result)[borrower_name]
    assert git(borrower, "show", "HEAD:kept.txt") == "one"


def test_shared_clone_created_before_removal(root: Path, remote: Path) -> None:
    source = clone(remote, root / "source")
    borrower = root / "late"
    reads = 0

    def references() -> ProcessReferences:
        nonlocal reads
        reads += 1
        if reads == 2:
            clone(source, borrower, shared=True)
        return ProcessReferences()

    result = run(root, dry_run=False, references=references)

    assert reads == 2
    assert result.removed == ()
    assert git(borrower, "show", "HEAD:kept.txt") == "one"


def test_shared_clone_kept_by_name_in_another_root_protects_its_source(
    root: Path, remote: Path
) -> None:
    source = clone(remote, root / "source" / "with spaces")
    other = root.parent / ".tmp"
    other.mkdir()
    borrower = clone(source, other / "sealed" / "copy", shared=True)
    objects = borrower / ".git" / "objects"
    (objects / "info" / "alternates").write_text(
        os.path.relpath(source / ".git" / "objects", objects) + "\n"
    )
    assert git(borrower, "show", "HEAD:kept.txt") == "one"
    host = row(root)
    host = host.model_copy(
        update={"temp_roots": (*host.temp_roots, ModelTempRoot(path=str(other)))}
    )

    overlay = root.parent / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "keep": {"name_words": ["sealed"]},
                "hosts": [host.model_dump(mode="json")],
            }
        )
    )
    handler = HandlerTempRetention(
        now=lambda: time.time() + LATER, references=ProcessReferences
    )

    result = handler.handle(
        ModelTempRetentionRequest(
            host_name=host.name, overlay_file=str(overlay), dry_run=False
        )
    )

    assert result.removed == ()
    assert "shared" in reasons(result)["source"]
    assert "keep list" in reasons(result)["sealed"]
    assert git(borrower, "show", "HEAD:kept.txt") == "one"


def test_shared_clone_borrowing_from_outside_the_roots_is_kept(
    root: Path, remote: Path
) -> None:
    clone(remote, root / "copy", shared=True)

    result = run(root)

    assert result.removed == ()
    assert "shared" in reasons(result)["copy"]


def test_shared_clone_unreadable_alternates_hold_stores_but_not_plain_entries(
    root: Path, remote: Path
) -> None:
    source = clone(remote, root / "source")
    borrower = clone(source, root / "borrower", shared=True)
    marker = borrower / ".git" / "objects" / "info" / "alternates"
    redirected = root.parent / "redirected"
    marker.rename(redirected)
    marker.symlink_to(redirected)
    (root / "done").mkdir()

    result = run(root)

    assert result.removed == (str(root / "done"),)
    assert "unreadable" in reasons(result)["source"]
    assert "unreadable" in reasons(result)["borrower"]


def test_shared_clone_incomplete_inventory_defers_removal(
    root: Path, remote: Path
) -> None:
    source = clone(remote, root / "a-source")
    clone(source, root / "borrower", shared=True)
    clock = iter((0.0, 0.0, 1.0)).__next__

    result = run_pass(
        row(root),
        load_bounds(),
        now=time.time() + LATER,
        uid=os.getuid(),
        references=ProcessReferences,
        used_percent=lambda _path: 10.0,
        budget_seconds=1.0,
        clock=clock,
    )

    assert result.budget_exhausted
    assert result.deferred_count == 2
    assert result.removed == ()
    assert source.is_dir()


@pytest.mark.parametrize(
    ("spoil", "expected"),
    [
        (lambda repo: (repo / "kept.txt").write_text("two\n"), "1 uncommitted"),
        (lambda repo: (repo / "new.txt").write_text("two\n"), "1 untracked"),
        (lambda repo: commit(repo, "local.txt"), "1 unpushed"),
        (
            lambda repo: (
                git(repo, "checkout", "--detach"),
                commit(repo, "detached.txt"),
                git(repo, "checkout", "main"),
                git(repo, "branch", "side", "HEAD@{1}"),
            ),
            "1 unpushed",
        ),
        (
            lambda repo: (
                (repo / "kept.txt").write_text("stashed\n"),
                git(repo, "stash"),
            ),
            "unpushed",
        ),
    ],
    ids=["uncommitted", "untracked", "unpushed", "unpushed-side-branch", "stash"],
)
def test_own_work_is_never_listed_and_is_named_with_its_reason(
    root: Path,
    remote: Path,
    spoil: Callable[[Path], object],
    expected: str,
) -> None:
    repo = clone(remote, root / "job" / "repo")
    spoil(repo)

    result = run(root, dry_run=False)

    assert result.removed == ()
    assert (root / "job").is_dir()
    assert expected in reasons(result)["job"]
    assert "job/repo" in reasons(result)["job"]
    assert result.kept_reasons == {"git work": 1}
    assert result.kept_named_count == 1


def test_a_repository_without_any_remote_is_unpushed(root: Path) -> None:
    repo = root / "job"
    repo.mkdir()
    git(repo, "init")
    commit(repo, "a.txt")

    result = run(root)

    assert result.removed == ()
    assert "1 unpushed" in reasons(result)["job"]


def test_a_bare_repository_with_unpushed_commits_is_kept(
    root: Path, remote: Path
) -> None:
    bare = root / "job" / "copy.git"
    bare.parent.mkdir()
    git(bare.parent, "clone", "--bare", "--no-hardlinks", str(remote), str(bare))

    result = run(root)

    # A bare clone keeps the branches as its own refs, on no remote ref.
    assert result.removed == ()
    assert "unpushed" in reasons(result)["job"]


def test_a_linked_work_tree_is_judged_by_its_own_head(
    root: Path, remote: Path, tmp_path: Path
) -> None:
    home = clone(remote, tmp_path / "home")
    git(home, "branch", "peer")
    git(home, "switch", "peer")
    commit(home, "peer-only.txt")
    git(home, "switch", "main")
    git(home, "worktree", "add", str(root / "clean" / "tree"), "-b", "mine")
    git(home, "worktree", "add", str(root / "dirty" / "tree"), "-b", "other")
    commit(root / "dirty" / "tree", "own.txt")

    result = run(root)

    # The peer branch stays in the clone that stays; only the work tree's own commit keeps a folder.
    assert result.removed == (str(root / "clean"),)
    assert "1 unpushed" in reasons(result)["dirty"]


@pytest.mark.parametrize(
    "spoil",
    [
        lambda peer: (peer / "kept.txt").write_text("two\n"),
        lambda peer: (
            (peer / "kept.txt").write_text("two\n"),
            git(peer, "add", "kept.txt"),
        ),
        lambda peer: (peer / "new.txt").write_text("two\n"),
        lambda peer: commit(peer, "linked.txt"),
    ],
    ids=["uncommitted", "staged", "untracked", "unpushed"],
)
@pytest.mark.parametrize("layout", ["outside", "sibling"])
@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("shared", [False, True], ids=["standalone", "shared_clone"])
def test_linked_worktree_unsaved(
    root: Path,
    tmp_path: Path,
    remote: Path,
    spoil: Callable[[Path], object],
    layout: str,
    dry_run: bool,
    shared: bool,
) -> None:
    origin = clone(remote, root / "source") if shared else remote
    main = clone(origin, root / "a-clone" / "repo", shared=shared)
    peer = tmp_path / "peer" if layout == "outside" else root / "b-peer"
    git(main, "worktree", "add", "--detach", str(peer))
    spoil(peer)
    clone(remote, root / "done" / "repo")

    head = git(peer, "rev-parse", "HEAD")
    status = git(peer, "status", "--porcelain")

    assert git(main, "status", "--porcelain") == ""

    result = run(root, dry_run=dry_run)

    assert result.removed == (str(root / "done"),)
    assert "linked worktree" in reasons(result)["a-clone"]
    if shared:
        assert "shared" in reasons(result)["source"]
    assert (root / "done").exists() is dry_run
    after_head = git(peer, "rev-parse", "HEAD")
    after_status = git(peer, "status", "--porcelain")
    assert (after_head, after_status) == (head, status)


def test_linked_worktree_unsaved_registered_before_removal(
    root: Path, remote: Path
) -> None:
    candidate = clone(remote, root / "job" / "repo")
    linked = root.parent / "linked-checkout"
    reads = 0

    def references() -> ProcessReferences:
        nonlocal reads
        reads += 1
        if reads == 2:
            git(candidate, "worktree", "add", "--detach", str(linked), "HEAD")
            (linked / "unsaved.txt").write_text("unsaved\n")
        return ProcessReferences()

    result = run(root, dry_run=False, references=references)

    assert reads == 2
    assert result.removed == ()
    assert candidate.is_dir()
    status = git(linked, "status", "--porcelain")
    assert status == "?? unsaved.txt"


def test_linked_worktree_registration_scope(root: Path, remote: Path) -> None:
    empty_marker = clone(remote, root / "empty-marker")
    (empty_marker / ".git" / "worktrees").mkdir()
    plain = root / "plain"
    (plain / "worktrees").mkdir(parents=True)
    (plain / "worktrees" / "entry").write_text("entry\n")
    redirected = clone(remote, root / "redirected")
    (redirected / ".git" / "worktrees").symlink_to(empty_marker / ".git" / "worktrees")
    kept = clone(remote, root / "linked")
    git(
        kept, "worktree", "add", "--detach", str(root.parent / "outside-linked"), "HEAD"
    )

    result = run(root, dry_run=True)

    assert {Path(path).name for path in result.removed} == {"empty-marker", "plain"}
    assert "linked worktree" in reasons(result)["linked"]
    assert "linked worktree" in reasons(result)["redirected"]


def test_a_repository_git_cannot_read_is_kept(root: Path) -> None:
    (root / "job").mkdir()
    (root / "job" / ".git").write_text("gitdir: /nowhere/at/all\n")

    result = run(root)

    assert result.removed == ()
    assert reasons(result)["job"].startswith("git work unreadable")


def test_reading_a_repository_changes_no_time_the_age_rule_reads(
    root: Path, remote: Path
) -> None:
    repo = clone(remote, root / "job" / "repo")
    os.utime(repo / "kept.txt", (1.0, 1.0))  # a stale index entry git would refresh
    before = (repo / ".git" / "index").stat().st_mtime_ns

    assert read_git_work(repo, root / "job", 30.0) == (True, 0, 0, 0)
    assert (repo / ".git" / "index").stat().st_mtime_ns == before


def test_git_is_not_pointed_elsewhere_by_the_callers_environment(
    root: Path, remote: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = clone(remote, root.parent / "other")
    repo = clone(remote, root / "job")
    commit(repo, "own.txt")
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))

    assert read_git_work(repo, root / "job", 30.0) == (True, 0, 0, 1)


def test_a_folder_inside_a_repository_does_not_borrow_the_outer_one(
    root: Path,
) -> None:
    git(root, "init")
    (root / "job" / ".git").mkdir(parents=True)

    assert read_git_work(root / "job", root / "job", 30.0) == (False, 0, 0, 0)


def test_git_work_reason_names_only_what_is_there() -> None:
    assert git_work_reason(True, 0, 0, 0) == ""
    assert git_work_reason(False, 0, 0, 0) == "git work unreadable"
    assert (
        git_work_reason(True, 2, 3, 4)
        == "git work: 2 uncommitted, 3 untracked, 4 unpushed"
    )


# ------------------------------------------------------------------------------------------ keep list


def test_keep_list_names_a_folder_by_a_word_and_by_a_path_inside(root: Path) -> None:
    for name in ("x-frozen-1", "job", "plain"):
        (root / name).mkdir()
        (root / name / "f").write_text("x")
    (root / "job" / "a" / ".onex_state" / "reports").mkdir(parents=True)
    (root / "events.sqlite").write_text("x")
    keep = ModelKeepList(
        name_words=("frozen",), paths=(".onex_state/reports", "*.sqlite")
    )

    result = run(root, keep=keep, dry_run=False)

    assert result.removed == (str(root / "plain"),)
    assert reasons(result) == {
        "events.sqlite": "keep list path: *.sqlite",
        "job": "keep list path: .onex_state/reports",
        "x-frozen-1": "keep list word: frozen",
    }
    assert sorted(p.name for p in root.iterdir()) == [
        "events.sqlite",
        "job",
        "x-frozen-1",
    ]


def test_keep_word_reason_ignores_blank_words_and_takes_the_first() -> None:
    assert keep_word_reason("abc", ("", "  ", "zz")) == ""
    assert keep_word_reason("abc", ("c", "a")) == "keep list word: c"


def test_keep_path_reason_matches_only_whole_trailing_components() -> None:
    assert keep_path_reason(("e", "x", "reports"), ("x/reports",)) != ""
    assert keep_path_reason(("e", "x", "reports", "f"), ("x/reports",)) == ""
    assert keep_path_reason(("reports",), ("x/reports",)) == ""
    assert keep_path_reason(("x",), ("x/reports",)) == ""
    assert keep_path_reason(("e", "ax", "reports"), ("x/reports",)) == ""


def test_handler_passes_the_declared_keep_list(root: Path, tmp_path: Path) -> None:
    (root / "a-sealed-run").mkdir()
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "keep": {"name_words": ["sealed"]},
                "hosts": [row(root).model_dump(mode="json")],
            }
        )
    )
    handler = HandlerTempRetention(
        now=lambda: time.time() + LATER, references=ProcessReferences
    )

    result = handler.handle(
        ModelTempRetentionRequest(
            host_name="pool-a", overlay_file=str(overlay), dry_run=True
        )
    )

    assert result.removed == ()
    assert reasons(result) == {"a-sealed-run": "keep list word: sealed"}


def test_the_declared_overlay_keeps_the_research_folders() -> None:
    keep = load_overlay(str(NODE_DIR / "overlay.yaml")).keep

    for name in ("run-hidden-1", "q-sealed", "rlane-q-passrunner2-0445.ctx"):
        assert keep_word_reason(name, keep.name_words), name
    for path in (
        ("job", ".onex_state", "rsd-hidden-checks"),
        ("job", ".omninode", "frozen-checks"),
        ("job", ".claude_scratch", "reports"),
        ("job", ".omninode", "delegation", "delegation.sqlite"),
        ("job", ".omninode", "delegation", "delegation.sqlite-wal"),
        ("onex-event-emit-effect-spool",),
        ("job", "onex", "event-emit-effect-spool"),
    ):
        assert keep_path_reason(path, keep.paths), path
    # A test run folder's own fixture database is not the delegation database.
    assert keep_path_reason(("job", "install0", "delegation.sqlite"), keep.paths) == ""
    assert keep_word_reason("pytest-tmp-rlane-q-fix1-2.ab", keep.name_words) == ""


# ------------------------------------------------------------------------- in use, and the report


def test_a_folder_a_process_takes_up_after_the_first_read_is_not_removed(
    root: Path,
) -> None:
    (root / "job").mkdir()
    held = ProcessReferences(directories=[root / "job"])
    reads = iter([ProcessReferences(), held])

    result = run(root, dry_run=False, references=lambda: next(reads))

    assert result.removed == ()
    assert result.busy == (str(root / "job"),)
    assert (root / "job").is_dir()


def test_work_written_between_the_read_and_the_removal_is_kept(root: Path) -> None:
    (root / "job").mkdir()
    reads = 0

    def references() -> ProcessReferences:
        nonlocal reads
        reads += 1
        if reads == 2:
            (root / "job" / "late-frozen").mkdir()
        return ProcessReferences()

    result = run(
        root,
        dry_run=False,
        references=references,
        keep=ModelKeepList(paths=("*-frozen",)),
    )

    assert result.removed == ()
    assert (root / "job").is_dir()
    assert result.kept_reasons == {"changed before removal": 1}


def test_the_report_groups_the_largest_classes_and_counts_why_entries_stay(
    root: Path,
) -> None:
    for name, size in (("tmp.Ab12", 3), ("tmp.Cd34", 3), ("run-one-7", 1)):
        (root / name).mkdir()
        (root / name / "f").write_bytes(b"x" * size * 1024 * 1024)

    result = run(root)

    assert [(c.name, c.count) for c in result.largest_classes] == [
        ("tmp*", 2),
        ("run-one*", 1),
    ]
    assert result.largest_classes[0].mib >= 6


def test_name_class() -> None:
    assert name_class("pytest-tmp-rlane-q-abc12") == "pytest-tmp-rlane*"
    assert name_class("tmp.Xy7Qa") == "tmp*"
    assert name_class("uv") == "uv"
    assert name_class("rdr3-abc") == "rdrN*"
    assert name_class("...") == "..."


@pytest.fixture
def seal() -> Iterator[Callable[[Path], None]]:
    """Make a folder unreadable for one test and give it back afterwards."""
    sealed: list[Path] = []

    def make(folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0)
        sealed.append(folder)
        if os.access(folder, os.R_OK):
            pytest.fail(
                "this user reads a mode 000 folder, so the case cannot be planted"
            )

    yield make
    for folder in sealed:
        folder.chmod(0o700)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("where", ["held", "held/deep/inside"])
def test_unreadable_folder_keeps_only_its_own_entry(
    root: Path,
    remote: Path,
    seal: Callable[[Path], None],
    where: str,
    dry_run: bool,
) -> None:
    clone(remote, root / "done")
    commit(clone(remote, root / "unpushed"), "local.txt")
    (clone(remote, root / "uncommitted") / "kept.txt").write_text("two\n")
    source = clone(remote, root / "source")
    clone(source, root / "borrower", shared=True)
    seal(root / where)

    result = run(root, dry_run=dry_run)

    assert result.removed == (str(root / "done"),)
    assert (root / "done").exists() is dry_run
    assert "unreadable folder" in reasons(result)["held"]
    assert "unpushed" in reasons(result)["unpushed"]
    assert "uncommitted" in reasons(result)["uncommitted"]
    assert "shared" in reasons(result)["source"]
    assert "shared" in reasons(result)["borrower"]


def test_unreadable_folder_owned_by_another_user_is_named(
    root: Path,
    remote: Path,
    seal: Callable[[Path], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A test cannot create a root owned folder, so one entry reports another owner.
    clone(remote, root / "done")
    seal(root / "private")
    real = Path.lstat

    def lstat(path: Path) -> os.stat_result:
        info = real(path)
        if path != root / "private":
            return info
        # Rebuild the whole result, block count included, with only the owner changed.
        fields, extra = info.__reduce__()[1]
        changed = list(fields)
        changed[stat.ST_UID] = info.st_uid + 1
        return os.stat_result(changed, extra)

    monkeypatch.setattr(Path, "lstat", lstat)

    result = run(root)

    assert result.removed == (str(root / "done"),)
    assert "unreadable folder" in reasons(result)["private"]
    assert result.kept_reasons["owned by another user"] == 1


def test_unreadable_folder_of_git_object_metadata_keeps_only_its_entry(
    root: Path, remote: Path, seal: Callable[[Path], None]
) -> None:
    clone(remote, root / "done")
    held = clone(remote, root / "held")
    seal(held / ".git" / "objects" / "info")

    result = run(root)

    assert result.removed == (str(root / "done"),)
    assert "unreadable folder" in reasons(result)["held"]


def test_unreadable_alternates_file_still_holds_every_git_store(
    root: Path, remote: Path
) -> None:
    source = clone(remote, root / "source")
    borrower = clone(source, root / "borrower", shared=True)
    marker = borrower / ".git" / "objects" / "info" / "alternates"
    marker.chmod(0)

    result = run(root)

    assert result.removed == ()
    assert "unreadable" in reasons(result)["source"]
