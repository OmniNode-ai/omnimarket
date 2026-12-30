# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Safety lines of the run folder removal, one whole run of the step for each.

Also what happens inside the folder while the archive is being proven. Every case
runs the complete generated program on real folders and a real scratch clone
under the test's own folder.
"""

from __future__ import annotations

import os
import shutil
import signal
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from .run_folder_world import CLAIM, END, LANE, RUN, World, good_world, tree_state

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/mountinfo").exists(),
    reason="the step reads /proc; lab hosts and CI are Linux",
)

_LATER = "2026-10-23T00:30:00Z"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = good_world(tmp_path)
    yield made
    pid = made.base / "started.pid"
    if pid.is_file():
        os.kill(int(pid.read_text()), signal.SIGKILL)
    made.close()


def _kept(world: World, reason: str) -> None:
    """The step ran, answered with ``reason``, and removed nothing."""
    done, answer = world.end()
    assert "Traceback" not in done.stderr, done.stderr[-2000:]
    assert world.run.is_dir(), "the run folder was removed"
    assert answer is not None, done.stdout
    assert answer["removed"] == [], answer
    assert reason in answer["kept"][RUN], answer


def _git_answers(world: World, words: str, instead: str) -> Path:
    """From now on a git command holding ``words`` does ``instead``; the rest is git."""
    real = shutil.which("git", path="/usr/local/bin:/usr/bin:/bin")
    assert real is not None
    seen = world.base / "git-failed"
    stub = world.bin / "git"
    stub.write_text(
        "#!/bin/bash\n"
        f"case \" $* \" in *' {words} '*) echo x >>'{seen}'; {instead};; esac\n"
        f'exec {real} "$@"\n'
    )
    stub.chmod(0o755)
    return seen


# -- a reading that fails is never a clean answer ------------------------------


@pytest.mark.parametrize(
    ("instead", "reason"),
    [
        ("exit 128", "unreadable-work"),
        ("kill -KILL $$", "unreadable-work"),
        ("printf '\\377\\001'; exit 0", "uncommitted-changes"),
    ],
    ids=["nonzero", "killed", "unreadable-output"],
)
def test_run_folder_kept_when_the_status_reading_fails(
    world: World, instead: str, reason: str
) -> None:
    (world.run / "notes.txt").write_text("not committed\n")
    seen = _git_answers(world, "status --porcelain", instead)
    before = tree_state(world.run)
    _kept(world, reason)
    assert seen.is_file()
    assert tree_state(world.run) == before


@pytest.mark.parametrize("instead", ["exit 128", "kill -KILL $$"])
def test_run_folder_kept_when_the_listing_of_leaning_trees_fails(
    world: World, instead: str
) -> None:
    """Only the listing names this tree, and it reads a file of the run folder."""
    tree = world.base / "elsewhere" / LANE / "tree"
    world.g(world.owner, "worktree", "add", "-q", "--detach", str(tree), world.sha)
    (tree / "borrowed").symlink_to(world.run / "notes.txt")
    seen = _git_answers(world, "worktree list", instead)
    _kept(world, "unreadable-leaned-on")
    assert seen.is_file()
    assert (tree / "borrowed").read_text() == "first\nsecond\n"


# -- only this lane's row that names this CLAIM closes it ----------------------


def _two_claims(world: World, *closing: str) -> None:
    """The run's CLAIM, a later CLAIM of the lane for another run, and ``closing``."""
    world.ledger = "".join(
        line + "\n"
        for line in (
            f"{CLAIM} | CLAIM | lane={LANE} | run={RUN}",
            f"{_LATER} | CLAIM | lane={LANE} | run=another-run",
            *closing,
        )
    )


def test_run_folder_kept_when_only_another_lane_closes_the_claim(
    world: World,
) -> None:
    _two_claims(
        world,
        f"{END} | TERMINAL | lane={LANE} | closes-CLAIM={_LATER}",
        f"{END} | TERMINAL | lane=lane-two | closes-CLAIM={CLAIM}",
    )
    _kept(world, "claim-not-closed")


def test_run_folder_kept_when_only_another_run_of_the_lane_is_closed(
    world: World,
) -> None:
    _two_claims(world, f"{END} | TERMINAL | lane={LANE} | closes-CLAIM={_LATER}")
    _kept(world, "claim-not-closed")


# -- the staged archive lasts before it counts as proven -----------------------


def test_run_folder_ends_with_every_archive_folder_synced_first(
    world: World,
) -> None:
    deep = world.run / "build" / "one" / "two"
    deep.mkdir(parents=True)
    (deep / "only.db").write_bytes(b"only copy\n")
    seen = world.base / "syncs"
    world.hook.write_text(
        "import os\n_real = os.fsync\n"
        "def _wrapped(fd):\n"
        f"    line = '%d %d\\n' % (os.fstat(fd).st_ino, os.path.lexists({str(world.archive)!r}))\n"
        f"    open({str(seen)!r}, 'a').write(line)\n"
        "    return _real(fd)\n"
        "os.fsync = _wrapped\n"
    )
    done, answer = world.end()
    assert answer is not None, done.stdout + done.stderr[-2000:]
    assert answer["removed"] == [RUN], answer
    unnamed = {
        int(number)
        for number, standing in (row.split() for row in seen.read_text().splitlines())
        if standing == "0"
    }
    folders = [world.archive, *(p for p in world.archive.rglob("*") if p.is_dir())]
    assert world.archive / "files" / "runs" / RUN / "build" / "one" / "two" in folders
    for folder in folders:
        assert folder.stat().st_ino in unnamed, folder


# -- while the archive is being proven -----------------------------------------


def _during_the_proof(world: World, body: str) -> Path:
    """Run ``body`` inside the archive proof, after its comparison."""
    proven = world.base / "proof-ran"
    indented = "".join(f"    {line}\n" for line in body.splitlines())
    world.hook.write_text(
        "import __main__, os, subprocess, time\n"
        "_H = __main__.HandlerRetentionEffects\n"
        "_real = _H._prove_archive\n"
        "def _wrapped(*a):\n"
        "    found = _real(*a)\n"
        f"    open({str(proven)!r}, 'w').write(found[0])\n"
        f"{indented}"
        "    return found\n"
        "_H._prove_archive = _wrapped\n"
    )
    return proven


def test_run_folder_kept_when_a_file_is_written_during_the_proof(
    world: World,
) -> None:
    late = world.run / "late.patch"
    proven = _during_the_proof(world, f"open({str(late)!r}, 'w').write('late\\n')")
    _kept(world, "changed-between-readings")
    assert proven.read_text() == ""
    assert late.read_text() == "late\n"


def test_run_folder_kept_when_a_file_is_changed_during_the_proof(
    world: World,
) -> None:
    only = world.run / "only.db"
    only.write_bytes(b"only copy\n")
    proven = _during_the_proof(world, f"open({str(only)!r}, 'a').write('more\\n')")
    _kept(world, "changed-between-readings")
    assert proven.read_text() == ""
    assert only.read_bytes() == b"only copy\nmore\n"


def test_run_folder_kept_when_a_process_enters_during_the_proof(
    world: World,
) -> None:
    pid = world.base / "started.pid"
    quiet = (
        "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL"
    )
    proven = _during_the_proof(
        world,
        f"p = subprocess.Popen(['sleep', '60'], cwd={str(world.run / 'src')!r}, {quiet})\n"
        f"open({str(pid)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(0.3)",
    )
    _kept(world, "process-inside")
    assert proven.read_text() == ""


def test_run_folder_kept_when_the_home_goes_silent_during_the_proof(
    world: World,
) -> None:
    """The second reading then needs commits the proven archive does not hold."""
    aside = world.base / "origin.aside"
    proven = _during_the_proof(
        world, f"os.rename({str(world.origin)!r}, {str(aside)!r})"
    )
    started = time.monotonic()
    _kept(world, "changed-between-readings")
    assert proven.read_text() == ""
    assert aside.is_dir()
    assert time.monotonic() - started < 120
