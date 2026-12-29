# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The removal of an ended run folder: it goes whole, or it stays untouched.

Every case runs the complete generated program on real folders and a real
scratch clone under the test's own folder.  Nothing outside it is removed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .run_folder_cases import GOES, SAFE, STAYS, Case, Kept
from .run_folder_world import LANE, RUN, World, good_world, tree_state

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/mountinfo").exists(),
    reason="the step reads /proc; lab hosts and CI are Linux",
)

_REPO_SRC = str(Path(__file__).resolve().parents[3] / "src")


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = good_world(tmp_path)
    yield made
    made.close()


def _assert_answered(done: subprocess.CompletedProcess[str]) -> None:
    assert "Traceback" not in done.stderr, done.stderr[-2000:]
    assert done.stdout.startswith(("LANE-RETENTION ", "LANE-RETENTION-KEPT ")), (
        done.stdout[-500:],
        done.stderr[-500:],
    )


def _assert_gone(world: World, done: Any, answer: dict[str, Any] | None) -> None:
    _assert_answered(done)
    assert answer is not None, done.stdout
    assert answer["removed"] == [RUN], answer
    assert answer["pruned"] == []
    assert not os.path.lexists(world.run)
    assert world.ctx.is_dir()


def _assert_stayed(
    world: World,
    before: dict[str, tuple[int, str]],
    done: Any,
    answer: dict[str, Any] | None,
    reason: str = "",
) -> None:
    _assert_answered(done)
    assert os.path.lexists(world.run), "the run folder was removed"
    assert tree_state(world.run) == before, "the run folder was changed"
    assert world.ctx.is_dir()
    if answer is None:
        assert done.stdout.startswith("LANE-RETENTION-KEPT ")
    else:
        assert answer["removed"] == []
        assert answer["kept"].get(RUN), answer
    if reason:
        said = done.stdout if answer is None else answer["kept"][RUN]
        assert reason in said, said


def _assert_held(world: World, kept: Kept | None) -> None:
    if kept is None:
        return
    for relative, data in kept.files:
        assert world.saved(relative) == data, relative
    for commit in kept.commits:
        assert world.recovered(commit), (
            f"{commit} is in neither the home nor the archive"
        )


# -- AC1 -----------------------------------------------------------------------


@pytest.mark.parametrize("case", GOES, ids=lambda c: c.name)
def test_run_folder_ends(world: World, case: Case) -> None:
    kept = case.setup(world)
    done, answer = world.end()
    _assert_gone(world, done, answer)
    assert answer is not None
    manifest = world.manifest()
    assert manifest["retention_version"] != 1
    assert (world.archive / "receipt.json").is_file()
    assert (world.archive / "result.txt").is_file()
    assert (
        world.archive / "files" / "runs" / f"{RUN}.ctx" / "result.txt"
    ).read_bytes() == b"done\n"
    _assert_held(world, kept)
    if case.note:
        assert case.note in json.dumps(answer), answer


def test_run_folder_ends_with_the_launchers_files_and_a_typed_answer(
    world: World,
) -> None:
    from omnimarket.nodes.node_remote_lane_effect.models.model_remote_lane_retention import (
        ModelRemoteLaneRetentionResult,
    )

    times = [
        os.stat(p).st_mtime_ns
        for p in (
            world.ctx / "repository",
            world.ctx / "prompt.txt",
            world.ctx / "ledger" / "ledger-rows.md",
            world.ctx / "run.rc",
        )
    ]
    assert times == sorted(times)
    assert times[-1] - times[0] < 10**9
    reflog = world.g(world.run, "rev-parse", "--absolute-git-dir").strip()
    assert Path(reflog, "logs/HEAD").read_text().startswith("0" * 40)
    done, answer = world.end()
    _assert_gone(world, done, answer)
    assert answer is not None
    line = done.stdout.strip()
    assert "\n" not in line
    assert len(line) < 2000
    typed = ModelRemoteLaneRetentionResult.model_validate(answer)
    assert typed.removed == [RUN]
    assert answer["kept"] == {f"{RUN}.ctx": "declared-days"}
    assert answer["removed_bytes"] > 0
    counts = dict(answer["file_counts"])
    walked = counts.pop("walked")
    assert walked > 0
    assert sum(counts.values()) == walked
    assert not (world.archive / "commits.bundle").exists()


def test_run_folder_ends_as_one_self_contained_program(world: World) -> None:
    program = world.program()
    assert not [
        line for line in program.splitlines() if line.startswith(("from .", "import ."))
    ]
    assert "omnimarket" not in "".join(
        line for line in program.splitlines() if line.startswith(("from ", "import "))
    )
    done, answer = world.end(program)
    _assert_gone(world, done, answer)


@pytest.mark.parametrize(
    ("owner", "record_run", "bundle"),
    [("acme", RUN, False), ("otherorg", RUN, False), ("acme", "rlane-other", True)],
    ids=["ordinary", "other-owner", "record-of-another-run"],
)
def test_run_folder_ends_through_the_dispatch_entry(
    world: World, tmp_path: Path, owner: str, record_run: str, bundle: bool
) -> None:
    """The launching side reads the owner from the job record beside the receipt."""
    world.point_home("otherorg", world.origin)
    job = Path(world.receipt["job"]["file"])
    text = job.read_text().replace("acme/widgets", f"{owner}/widgets")
    job.write_text(text.replace(RUN, record_run))
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "root": str(world.lab),
                "receipt": world.receipt,
                "ledger": world.ledger,
                "delete": True,
            }
        )
    )
    built = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_remote_lane_effect.run_retention",
            "--script",
            str(request),
        ],
        env={**os.environ, "PYTHONPATH": _REPO_SRC},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    done, answer = world.end(built.stdout)
    _assert_gone(world, done, answer)
    assert (world.archive / "commits.bundle").is_file() is bundle


# -- AC2 -----------------------------------------------------------------------


@pytest.mark.parametrize("case", STAYS, ids=lambda c: c.name)
def test_run_folder_kept(world: World, case: Case) -> None:
    case.setup(world)
    before = tree_state(world.run)
    done, answer = world.end()
    if case.name.endswith(("between_readings",)):
        assert world.run.is_dir(), "the run folder was removed"
        assert answer is None or answer["removed"] == []
        return
    _assert_stayed(world, before, done, answer, case.reason)


@pytest.mark.parametrize("case", SAFE, ids=lambda c: c.name)
def test_run_folder_kept_or_recoverable(world: World, case: Case) -> None:
    held = case.setup(world)
    before = tree_state(world.run)
    done, answer = world.end()
    _assert_answered(done)
    if world.run.is_dir():
        assert tree_state(world.run) == before
        return
    assert answer is not None
    assert answer["removed"] == [RUN]
    world.g(world.owner, "worktree", "prune")
    _assert_held(world, held)


def _crash_after(world: World, name: str) -> None:
    """The program dies right after it has removed the file called ``name``."""
    world.hook.write_text(
        "import os\n_u = os.unlink\n"
        "def _wrapped(path, *a, **k):\n"
        "    _u(path, *a, **k)\n"
        f"    if os.path.basename(os.fsdecode(path)) == {name!r}:\n"
        "        os._exit(137)\n"
        "os.unlink = os.remove = _wrapped\n"
    )


@pytest.mark.parametrize("victim", ["only.db", "code.py"])
def test_run_folder_kept_after_a_removal_cut_off(world: World, victim: str) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    _crash_after(world, victim)
    done, _ = world.end()
    assert done.returncode == 137, "the removal was never reached"
    assert world.note.is_file()
    world.hook.unlink()
    (world.run / "late.patch").write_text("written into the remainder\n")
    before = tree_state(world.run)
    done, answer = world.end()
    _assert_stayed(world, before, done, answer, "remainder")
    # The way back: the launcher's removal switched off, the same remainder.
    (world.run / "later.db").write_bytes(b"new\n")
    before, context = tree_state(world.run), tree_state(world.ctx)
    world.delete = False
    done, answer = world.end()
    _assert_stayed(world, before, done, answer)
    assert tree_state(world.ctx) == context


def _archived_but_not_removed(world: World) -> None:
    """A first call that stops at the exclusive note: the archive is complete."""
    world.hook.write_text(
        "import os\n_o = os.open\n"
        "def _wrapped(path, flags, *a, **k):\n"
        "    if flags & os.O_EXCL and str(path).endswith('.removal-begun'):\n"
        "        raise OSError(28, 'full')\n"
        "    return _o(path, flags, *a, **k)\n"
        "os.open = _wrapped\n"
    )
    before = tree_state(world.run)
    done, answer = world.end()
    _assert_stayed(world, before, done, answer)
    assert (world.archive / "manifest.json").is_file()
    world.hook.unlink()


def test_run_folder_kept_control_an_identical_archive_is_accepted(world: World) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    _archived_but_not_removed(world)
    done, answer = world.end()
    _assert_gone(world, done, answer)


@pytest.mark.parametrize(
    "damaged",
    ["receipt.json", "result.txt", f"files/runs/{RUN}/only.db"],
    ids=["receipt", "result", "file"],
)
def test_run_folder_kept_over_a_damaged_archive(world: World, damaged: str) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    _archived_but_not_removed(world)
    (world.archive / damaged).write_bytes(b"damaged\n")
    before = tree_state(world.run)
    done, answer = world.end()
    _assert_stayed(world, before, done, answer)
    assert (world.archive / damaged).read_bytes() == b"damaged\n"


def _fail_sync(world: World, number: int, counter: Path) -> None:
    world.hook.write_text(
        "import os\n_f = os.fsync\n_n = [0]\n"
        "def _wrapped(fd):\n"
        "    _n[0] += 1\n"
        f"    open({str(counter)!r}, 'a').write('x')\n"
        f"    if _n[0] == {number}:\n"
        "        raise OSError(5, 'sync failed')\n"
        "    return _f(fd)\n"
        "os.fsync = _wrapped\n"
    )


def test_run_folder_kept_when_any_sync_fails(tmp_path: Path) -> None:
    counter = tmp_path / "count"
    control = good_world(tmp_path / "control")
    _fail_sync(control, 0, counter)
    done, answer = control.end()
    _assert_gone(control, done, answer)
    total = len(counter.read_text())
    assert total >= 5, "the archive, its folders and the note are synced"
    for number in range(1, total + 1):
        world = good_world(tmp_path / f"s{number}")
        _fail_sync(world, number, tmp_path / f"count{number}")
        before = tree_state(world.run)
        done, answer = world.end()
        _assert_stayed(world, before, done, answer)
        world.close()


def test_run_folder_kept_when_a_result_appears_during_the_copy(world: World) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    world.hook.write_text(
        "import os\n_f = os.fsync\n_done = []\n"
        "def _wrapped(fd):\n"
        "    if not _done:\n"
        "        _done.append(1)\n"
        f"        open({str(world.run / 'report.md')!r}, 'w').write('late\\n')\n"
        "    return _f(fd)\n"
        "os.fsync = _wrapped\n"
    )
    done, answer = world.end()
    _assert_answered(done)
    assert (world.run / "report.md").read_text() == "late\n"
    assert answer is None or answer["removed"] == []


# -- AC3 -----------------------------------------------------------------------


def _neighbours(world: World) -> None:
    """Another job's folders and an aged version-1 archive of it."""
    for folder in (f"runs/{RUN}x", f"runs/{RUN}x.ctx", "runs/other", "runs/other.ctx"):
        (world.lab / folder).mkdir()
        (world.lab / folder / "work.txt").write_text("theirs\n")
    aged = world.lab / "reports" / "lane-two" / "old-run"
    aged.mkdir(parents=True)
    identity = {"lane": "lane-two", "run_id": "old-run"}
    (aged / "manifest.json").write_text(
        json.dumps(
            {**identity, "retention_version": 1, "ended_at": "2020-01-01T00:00:00Z"}
        )
    )
    (aged / "receipt.json").write_text(
        json.dumps({**identity, "final": True, "status": "done"})
    )
    same_lane = world.lab / "reports" / LANE / "old-run"
    same_lane.mkdir(parents=True)
    (same_lane / "manifest.json").write_text('{"retention_version": 2}\n')


def _everything_else(world: World) -> list[object]:
    others = [
        tree_state(world.lab / "runs" / name)
        for name in (
            f"{RUN}.ctx",
            f"{RUN}x",
            f"{RUN}x.ctx",
            "other",
            "other.ctx",
        )
    ]
    return [
        *others,
        tree_state(world.lab / "reports" / "lane-two"),
        tree_state(world.lab / "reports" / LANE / "old-run"),
        world.shared_state(),
        tree_state(world.owner / ".git" / "worktrees"),
    ]


@pytest.mark.parametrize("delete", [True, False], ids=["removing", "listing"])
def test_run_folder_only_the_run_folder_changes(world: World, delete: bool) -> None:
    _neighbours(world)
    (world.run / "only.db").write_bytes(b"only copy\n")
    world.g(world.owner, "update-ref", f"refs/lab-run/{RUN}", world.sha)
    world.g(world.owner, "update-ref", f"refs/lab-run/out-{RUN}", world.sha)
    world.delete = delete
    before = _everything_else(world)
    done, answer = world.end()
    _assert_answered(done)
    assert answer is not None
    assert answer["removed"] == ([RUN] if delete else [])
    assert world.run.is_dir() is not delete
    assert _everything_else(world) == before
    # A non-empty kept map is what makes the launcher skip its own cleanup.
    assert f"{RUN}.ctx" in answer["kept"]
    assert answer["kept"][f"{RUN}.ctx"] == "declared-days"
    assert answer["pruned"] == []


def test_run_folder_only_reads_when_it_keeps(world: World) -> None:
    _neighbours(world)
    (world.run / "draft.txt").write_text("unsaved\n")
    before = _everything_else(world)
    run_before = tree_state(world.run)
    done, answer = world.end()
    _assert_stayed(world, run_before, done, answer)
    assert _everything_else(world) == before


def test_run_folder_only_declares_what_it_may_drop_and_trust() -> None:
    import yaml

    contract = yaml.safe_load(
        (
            Path(_REPO_SRC) / "omnimarket/nodes/node_remote_lane_effect/contract.yaml"
        ).read_text()
    )
    declared = contract["retention_declared"]
    assert set(declared["disposable_folder_names"]) == {
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        "node_modules",
    }
    assert set(declared["protected_branches"]) == {"dev", "main"}
