# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ways the removal of an ended run folder could lose work, one check each.

Every case runs the complete generated program, or the typed entry, on real
folders and a real scratch clone under the test's own folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .run_folder_world import (
    _PREAMBLE,
    CLAIM,
    LANE,
    RUN,
    UNIT,
    World,
    good_world,
    tree_state,
)

pytestmark = pytest.mark.skipif(
    not Path("/proc/self/mountinfo").exists(),
    reason="the step reads /proc; lab hosts and CI are Linux",
)

_SRC = Path(__file__).resolve().parents[3] / "src"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    made = good_world(tmp_path)
    yield made
    made.close()


def _kept(world: World, reason: str = "") -> str:
    """The step ran, answered, and left the run folder exactly as it was."""
    before = tree_state(world.run)
    done, answer = world.end()
    assert "Traceback" not in done.stderr, done.stderr[-2000:]
    assert world.run.is_dir(), "the run folder was removed"
    assert tree_state(world.run) == before
    if answer is None:
        said = done.stdout
        assert said.startswith("LANE-RETENTION-KEPT "), said
    else:
        assert answer["removed"] == [], answer
        said = answer["kept"][RUN]
    assert reason in said, said
    return str(said)


def _goes(world: World) -> None:
    done, answer = world.end()
    assert "Traceback" not in done.stderr, done.stderr[-2000:]
    assert answer is not None, done.stdout
    assert answer["removed"] == [RUN], answer


def _reflog_commit(world: World, name: str) -> str:
    commit = world.commit(world.run, name, f"left behind {name}\n")
    world.g(world.run, "checkout", "-q", "--detach", world.sha)
    return commit


def _earlier_pass(world: World) -> None:
    """A pass that wrote the whole archive and then kept the folder."""
    world.hook.write_text(
        "import os\n_o = os.open\n"
        "def _wrapped(path, *a, **k):\n"
        "    if str(path).endswith('.removal-begun'):\n"
        "        raise PermissionError(13, 'no', str(path))\n"
        "    return _o(path, *a, **k)\n"
        "os.open = _wrapped\n"
    )
    done, _answer = world.end()
    assert world.run.is_dir()
    assert (world.archive / "manifest.json").is_file(), done.stdout
    world.hook.unlink()


def _after_rename(world: World, body: str) -> None:
    """Run ``body`` once, as soon as the archive has its final name."""
    indented = "".join(f"        {line}\n" for line in body.splitlines())
    world.hook.write_text(
        "import pathlib\n_real = pathlib.Path.rename\n"
        f"ARCHIVE = pathlib.Path({str(world.archive)!r})\n"
        "def _wrapped(self, target):\n"
        "    found = _real(self, target)\n"
        "    if pathlib.Path(target) == ARCHIVE:\n"
        f"{indented}"
        "    return found\n"
        "pathlib.Path.rename = _wrapped\n"
    )


def _at_first_sync(world: World, body: str) -> None:
    indented = "".join(f"        {line}\n" for line in body.splitlines())
    world.hook.write_text(
        "import os\n_real = os.fsync\n_done = []\n"
        "def _wrapped(fd):\n"
        "    if not _done:\n"
        "        _done.append(1)\n"
        f"{indented}"
        "    return _real(fd)\n"
        "os.fsync = _wrapped\n"
    )


# -- an archive that already stands -------------------------------------------


def test_run_folder_ends_over_the_archive_of_an_earlier_pass(world: World) -> None:
    commit = _reflog_commit(world, "extra.txt")
    _earlier_pass(world)
    _goes(world)
    assert world.recovered(commit)
    bundle = (world.archive / "commits.bundle").read_bytes()
    assert world.manifest()["bundle_sha256"] == hashlib.sha256(bundle).hexdigest()


def test_run_folder_kept_when_the_standing_bundle_is_cut_short(world: World) -> None:
    _reflog_commit(world, "extra.txt")
    _earlier_pass(world)
    bundle = world.archive / "commits.bundle"
    bundle.write_bytes(bundle.read_bytes()[:20])
    _kept(world, "archive-differs")


def test_run_folder_kept_when_a_later_commit_is_in_no_standing_bundle(
    world: World,
) -> None:
    _reflog_commit(world, "extra.txt")
    _earlier_pass(world)
    _reflog_commit(world, "later.txt")
    _kept(world, "archive-differs")


def test_run_folder_kept_when_the_standing_bundle_holds_other_commits(
    world: World,
) -> None:
    """The recorded digest matches, but the bundle does not give back the commit."""
    first = _reflog_commit(world, "extra.txt")
    _earlier_pass(world)
    bundle = world.archive / "commits.bundle"
    other = world.base / "other.bundle"
    world.g(world.owner, "update-ref", "refs/keep/other", world.sha)
    world.g(world.owner, "bundle", "create", str(other), "refs/keep/other")
    bundle.write_bytes(other.read_bytes())
    manifest = world.manifest()
    manifest["bundle_sha256"] = hashlib.sha256(bundle.read_bytes()).hexdigest()
    (world.archive / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    assert first
    _kept(world, "archive-differs")


# -- the archive on disk, read again -------------------------------------------


@pytest.mark.parametrize(
    "damaged",
    [
        f"files/runs/{RUN}/only.db",
        "commits.bundle",
        "manifest.json",
        "receipt.json",
        "result.txt",
    ],
    ids=["file", "bundle", "manifest", "receipt", "result"],
)
def test_run_folder_kept_when_the_archive_is_cut_short_after_the_copy(
    world: World, damaged: str
) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    _reflog_commit(world, "extra.txt")
    _after_rename(world, f"(ARCHIVE / {damaged!r}).write_bytes(b'short')")
    _kept(world, "archive-differs")


def test_run_folder_kept_when_a_file_is_missing_from_the_archive(world: World) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    _after_rename(world, f"(ARCHIVE / 'files/runs/{RUN}/only.db').unlink()")
    _kept(world, "archive-differs")


# -- the archive changed after its proof ----------------------------------------


def _at_second_walk(world: World, body: str) -> Path:
    """Run ``body`` as the second reading starts to walk the run folder.

    The proof of the archive is over by then, and no removal note stands yet.
    """
    seen = world.base / "second-walk"
    indented = "".join(f"        {line}\n" for line in body.splitlines())
    world.hook.write_text(
        "import __main__, os, pathlib\n"
        "_H = __main__.HandlerRetentionEffects\n"
        "_real = _H._walk\n_walks = []\n"
        "def _wrapped(*a):\n"
        "    _walks.append(1)\n"
        "    if len(_walks) == 2:\n"
        f"        pathlib.Path({str(seen)!r}).write_text('reached')\n"
        f"{indented}"
        "    return _real(*a)\n"
        "_H._walk = _wrapped\n"
    )
    return seen


_OLD_TIME = "os.utime(p, ns=(t.st_atime_ns, t.st_mtime_ns), follow_symlinks=False)"


@pytest.mark.parametrize(
    "damage",
    [
        "p.unlink()",
        f"os.truncate(p, 3)\n{_OLD_TIME}",
        f"p.write_bytes(b'another file, longer\\n')\n{_OLD_TIME}",
        "os.utime(p, ns=(t.st_atime_ns, t.st_mtime_ns + 1_000_000_000))",
        # A link of the same length and time: only the kind differs.
        f"p.unlink()\np.symlink_to('x' * t.st_size)\n{_OLD_TIME}",
    ],
    ids=["deleted", "cut-shorter", "other-size", "other-time", "other-kind"],
)
def test_run_folder_kept_when_an_archived_file_changes_after_the_proof(
    world: World, damage: str
) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    copy = world.archive / "files" / "runs" / RUN / "only.db"
    seen = _at_second_walk(
        world, f"p = pathlib.Path({str(copy)!r})\nt = p.stat()\n{damage}"
    )
    before = tree_state(world.run)
    done, answer = world.end()
    assert seen.is_file(), done.stdout + done.stderr[-2000:]
    assert answer is not None, done.stdout + done.stderr[-2000:]
    assert answer["removed"] == [], answer
    assert answer["kept"][RUN] == "archive-differs"
    assert answer["archive"] == str(world.archive)
    assert tree_state(world.run) == before
    assert not world.note.exists()


# A damage of the proven archive that keeps the size and puts the old time back.
_REPLACED = (
    "other = p.with_name('other')\n"
    "other.write_bytes(b'x' * t.st_size)\n"
    "os.utime(other, ns=(t.st_atime_ns, t.st_mtime_ns))\n"
    "os.replace(other, p)"
)
_REWRITTEN = f"p.write_bytes(b'x' * t.st_size)\n{_OLD_TIME}"


def _kept_for_the_archive(world: World, seen: Path) -> None:
    before = tree_state(world.run)
    done, answer = world.end()
    assert seen.is_file(), done.stdout + done.stderr[-2000:]
    assert answer is not None, done.stdout + done.stderr[-2000:]
    assert answer["removed"] == [], answer
    assert answer["kept"][RUN] == "archive-differs"
    assert answer["archive"] == str(world.archive)
    assert tree_state(world.run) == before
    assert not world.note.exists()


@pytest.mark.parametrize(
    "damage",
    ["p.unlink()", f"os.truncate(p, 3)\n{_OLD_TIME}", _REPLACED],
    ids=["deleted", "cut", "replaced-same-size"],
)
@pytest.mark.parametrize("name", ["commits.bundle", "manifest.json"])
def test_run_folder_kept_when_a_record_of_the_archive_changes_after_the_proof(
    world: World, name: str, damage: str
) -> None:
    """The bundle can be the only copy of an unpushed commit."""
    _reflog_commit(world, "extra.txt")
    record = world.archive / name
    seen = _at_second_walk(
        world, f"p = pathlib.Path({str(record)!r})\nt = p.stat()\n{damage}"
    )
    _kept_for_the_archive(world, seen)


_LINK_TO_COPY = "import shutil\nshutil.copy2(p, AWAY)\np.unlink()\np.symlink_to(AWAY)"
# The folder of the archived file moves away whole, so the file keeps its number
# and every time; only following the link would miss what stands there now.
_LINK_TO_ITSELF = (
    "os.rename(p.parent, AWAY)\np.parent.mkdir()\np.symlink_to(AWAY / p.name)"
)


@pytest.mark.parametrize(
    "damage",
    [_LINK_TO_COPY, _LINK_TO_ITSELF, "p.chmod(0)", _REWRITTEN],
    ids=["link-to-equal-copy", "link-to-itself", "mode-000", "same-size-old-time"],
)
def test_run_folder_kept_when_an_archived_file_is_swapped_after_the_proof(
    world: World, damage: str
) -> None:
    _reflog_commit(world, "extra.txt")
    (world.run / "only.db").write_bytes(b"only copy\n")
    copy = world.archive / "files" / "runs" / RUN / "only.db"
    seen = _at_second_walk(
        world,
        f"p = pathlib.Path({str(copy)!r})\nt = p.stat()\n"
        f"AWAY = pathlib.Path({str(world.base / 'away')!r})\n{damage}",
    )
    _kept_for_the_archive(world, seen)


def test_run_folder_kept_when_an_archived_file_with_two_names_is_rewritten(
    world: World,
) -> None:
    """A second name must not hide a rewrite that keeps size and time."""
    (world.run / "only.db").write_bytes(b"only copy\n")
    copy = world.archive / "files" / "runs" / RUN / "only.db"
    second = world.base / "second-name"
    seen = _at_second_walk(
        world, f"p = pathlib.Path({str(copy)!r})\nt = p.stat()\n{_REWRITTEN}"
    )
    with world.hook.open("a") as handle:
        handle.write(
            "_rename = pathlib.Path.rename\n"
            "def _named(self, target):\n"
            "    found = _rename(self, target)\n"
            f"    if pathlib.Path(target) == pathlib.Path({str(world.archive)!r}):\n"
            f"        os.link({str(copy)!r}, {str(second)!r})\n"
            "    return found\n"
            "pathlib.Path.rename = _named\n"
        )
    _kept_for_the_archive(world, seen)
    assert second.stat().st_nlink == 2


def test_run_folder_ends_with_an_unpushed_commit_and_an_untouched_archive(
    world: World,
) -> None:
    """The step's own sync and note change no stamp that the last look reads."""
    commit = _reflog_commit(world, "extra.txt")
    (world.run / "only.db").write_bytes(b"only copy\n")
    _goes(world)
    assert world.recovered(commit)


# -- two requests for one folder ------------------------------------------------


def _start_end(world: World, hook: Path, script: Path) -> subprocess.Popen[str]:
    """A second caller of its own: the complete program, in its own process."""
    with script.open() as handle:
        return subprocess.Popen(
            ["/bin/sh"],
            stdin=handle,
            env={**world.env, "RUN_FOLDER_HOOK": str(hook)},
            cwd=world.base,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )


def _script(world: World) -> Path:
    program = world.program()
    marker = "\nrequest = json.loads("
    assert program.count(marker) == 1, "the program's request line moved"
    script = world.base / "end.sh"
    script.write_text(program.replace(marker, _PREAMBLE + marker))
    return script


def _answer_of(proc: subprocess.Popen[str]) -> dict[str, Any]:
    out, err = proc.communicate(timeout=90)
    assert "Traceback" not in err, err[-2000:]
    line = out.strip().splitlines()[-1] if out.strip() else ""
    assert line.startswith("LANE-RETENTION "), out + err[-2000:]
    return dict(json.loads(line.partition(" ")[2]))


def _meet(base: Path) -> str:
    """Hook lines: stop here until both callers have arrived."""
    return (
        "import os, pathlib, time\n"
        f"_BASE = pathlib.Path({str(base)!r})\n"
        "def _meet():\n"
        "    (_BASE / f'arrived-{os.getpid()}').write_text('')\n"
        "    for _ in range(1500):\n"
        "        if len(list(_BASE.glob('arrived-*'))) >= 2:\n"
        "            return\n"
        "        time.sleep(0.02)\n"
        "    raise RuntimeError('the second caller never arrived')\n"
        "def _wait_for_the_loser():\n"
        "    for _ in range(1500):\n"
        "        if (_BASE / 'loser-answered').exists():\n"
        "            return\n"
        "        time.sleep(0.02)\n"
    )


_AT_THE_ARCHIVE = f"""
_real = pathlib.Path.rename
def _wrapped(self, target):
    if pathlib.Path(target).name != {RUN!r}:
        return _real(self, target)
    _meet()
    found = _real(self, target)
    _wait_for_the_loser()
    return found
pathlib.Path.rename = _wrapped
"""
_AT_THE_NOTE = """
_real = os.open
def _wrapped(path, flags, *a, **k):
    if not str(path).endswith('.removal-begun'):
        return _real(path, flags, *a, **k)
    _meet()
    found = _real(path, flags, *a, **k)
    _wait_for_the_loser()
    return found
os.open = _wrapped
"""


@pytest.mark.parametrize(
    ("meeting", "standing"),
    [(_AT_THE_ARCHIVE, False), (_AT_THE_NOTE, True)],
    ids=["at-the-archive", "at-the-note"],
)
def test_run_folder_kept_by_the_loser_of_two_requests_at_once(
    world: World, meeting: str, standing: bool
) -> None:
    if standing:
        _earlier_pass(world)
    hook = world.base / "meet.py"
    hook.write_text(_meet(world.base) + meeting)
    script = _script(world)
    callers = [_start_end(world, hook, script), _start_end(world, hook, script)]
    try:
        for _ in range(3000):
            done = [proc for proc in callers if proc.poll() is not None]
            if done:
                break
            time.sleep(0.02)
        assert done, "neither caller ended"
        lost = _answer_of(done[0])
        (world.base / "loser-answered").write_text("")
        won = _answer_of(next(proc for proc in callers if proc is not done[0]))
    finally:
        for proc in callers:
            proc.kill()
    assert lost["removed"] == [], lost
    assert lost["kept"][RUN] == "another-request-removing", lost
    assert won["removed"] == [RUN], won
    assert not world.run.exists()


def test_run_folder_kept_answer_when_the_folder_goes_during_the_reading(
    world: World,
) -> None:
    script = _script(world)
    gone = world.base / "winner-done"
    hook = world.base / "late.py"
    hook.write_text(
        "import __main__, pathlib, subprocess\n"
        "_H = __main__.HandlerRetentionEffects\n"
        "_real = _H._walk\n_walks = []\n"
        "def _wrapped(*a):\n"
        "    _walks.append(1)\n"
        "    if len(_walks) == 1:\n"
        f"        with open({str(script)!r}) as handle:\n"
        "            done = subprocess.run(['/bin/sh'], stdin=handle, "
        "capture_output=True, text=True, env={**__import__('os').environ, "
        "'RUN_FOLDER_HOOK': ''})\n"
        f"        pathlib.Path({str(gone)!r}).write_text(done.stdout)\n"
        "    return _real(*a)\n"
        "_H._walk = _wrapped\n"
    )
    loser = _answer_of(_start_end(world, hook, script))
    assert f'"removed": ["{RUN}"]' in gone.read_text()
    assert loser["removed"] == [], loser
    assert loser["kept"][RUN] == "folder-gone", loser


def test_run_folder_kept_answer_after_another_request_removed_the_folder(
    world: World,
) -> None:
    _goes(world)
    done, answer = world.end()
    assert answer is not None, done.stdout + done.stderr[-2000:]
    assert answer["removed"] == [], answer
    assert answer["kept"][RUN] == "folder-gone", answer


def test_run_folder_kept_when_the_second_walk_fails(world: World) -> None:
    seen = _at_second_walk(world, "raise PermissionError(13, 'no', 'run')")
    before = tree_state(world.run)
    done, answer = world.end()
    assert seen.is_file(), done.stdout + done.stderr[-2000:]
    assert answer is not None, done.stdout + done.stderr[-2000:]
    assert answer["removed"] == [], answer
    assert answer["kept"][RUN] == "unreadable-nested"
    assert tree_state(world.run) == before
    assert not world.note.exists()


# -- a disposable entry rewritten between the readings --------------------------


@pytest.mark.parametrize("restore", [False, True], ids=["new-time", "old-time"])
def test_run_folder_kept_when_a_disposable_file_changes_between_readings(
    world: World, restore: bool
) -> None:
    cached = world.run / "build" / "__pycache__" / "mod.pyc"
    cached.parent.mkdir(parents=True)
    cached.write_bytes(b"first\n")
    body = f"p = {str(cached)!r}\nt = os.stat(p)\nopen(p, 'w').write('other\\n')\n"
    if restore:
        body += "os.utime(p, ns=(t.st_atime_ns, t.st_mtime_ns))\n"
    _at_first_sync(world, body)
    done, answer = world.end()
    assert answer is not None, done.stdout + done.stderr[-1000:]
    assert answer["removed"] == [], answer
    assert answer["kept"][RUN] == "changed-between-readings"
    assert cached.read_bytes() == b"other\n"


# -- two claims of one lane with one timestamp ----------------------------------


@pytest.mark.parametrize(
    ("terminals", "expected"), [(1, "claim-not-closed"), (2, "")], ids=["one", "two"]
)
def test_run_folder_kept_until_each_claim_of_one_timestamp_is_closed(
    terminals: int, expected: str
) -> None:
    from omnimarket.nodes.node_remote_lane_effect.handlers.handler_retention_decision import (
        HandlerRetentionDecision,
    )
    from omnimarket.nodes.node_remote_lane_effect.models.model_retention_readings import (
        LedgerRow,
    )

    rows = [
        LedgerRow(CLAIM, "CLAIM", LANE, RUN, ""),
        LedgerRow(CLAIM, "CLAIM", LANE, "another-run", ""),
    ]
    rows += [LedgerRow("z", "TERMINAL", LANE, "", CLAIM)] * terminals
    assert (
        HandlerRetentionDecision.claim_proof(tuple(rows), CLAIM, LANE, RUN) == expected
    )


def test_run_folder_kept_by_a_shared_timestamp_in_the_record(world: World) -> None:
    first, closing = world.ledger.splitlines(keepends=True)
    second = f"{CLAIM} | CLAIM | lane={LANE} | run=another-run\n"
    world.ledger = first + second + closing
    _kept(world, "claim-not-closed")


# -- another tree of this lane that leans on the folder --------------------------


def _lane_tree(world: World) -> Path:
    tree = world.registry / "omni_worktrees" / LANE / "beside"
    world.g(world.base, "init", "-q", str(tree))
    return tree


def test_run_folder_kept_by_a_link_inside_another_trees_git_data(world: World) -> None:
    tree = _lane_tree(world)
    (tree / ".git" / "hooks" / "borrowed").symlink_to(world.run / "notes.txt")
    _kept(world, "leaned-on")


def test_run_folder_kept_by_a_link_in_the_store_of_a_linked_tree(world: World) -> None:
    tree = world.registry / "omni_worktrees" / LANE / "linked"
    world.g(world.owner, "worktree", "add", "-q", "--detach", str(tree), world.sha)
    private = Path(world.g(tree, "rev-parse", "--absolute-git-dir"))
    (private / "borrowed").symlink_to(world.run / "notes.txt")
    _kept(world, "leaned-on")


def test_run_folder_kept_by_borrowed_objects(world: World) -> None:
    tree = _lane_tree(world)
    (world.run / "build").mkdir()
    info = tree / ".git" / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_text(f"{world.run / 'build'}\n")
    _kept(world, "leaned-on")


def test_run_folder_kept_by_a_registered_tree_outside_the_lane_folder(
    world: World,
) -> None:
    tree = world.base / "elsewhere" / LANE / "tree"
    world.g(world.owner, "worktree", "add", "-q", "--detach", str(tree), world.sha)
    (tree / "borrowed").symlink_to(world.run / "notes.txt")
    _kept(world, "leaned-on")


def test_run_folder_kept_by_a_bare_repository_below_it(world: World) -> None:
    (world.run / "build").mkdir()
    world.g(world.base, "init", "-q", "--bare", str(world.run / "build" / "made.git"))
    _kept(world, "nested-repository")


# -- who else holds the folder --------------------------------------------------


def test_run_folder_kept_by_a_process_naming_the_linked_lab_path(
    tmp_path: Path,
) -> None:
    world = World(tmp_path)
    real = tmp_path / "real" / "lab-run"
    (real / "runs").mkdir(parents=True)
    world.lab.symlink_to(real, target_is_directory=True)
    world.seed()
    world.start()
    world.finish()
    try:
        world.spawn(
            [sys.executable, "-c", "import time; time.sleep(60)", str(world.run)]
        )
        _kept(world, "process-inside")
    finally:
        world.close()


def test_run_folder_kept_by_a_kept_word_of_the_context_record(world: World) -> None:
    # A second file: the one that holds the claim keeps the time the start gave it.
    (world.ctx / "ledger" / "status-rows.md").write_text(
        f"{CLAIM} | STATUS | lane={LANE} | worktree=kept:{world.run}/sub:why\n"
    )
    _kept(world, "kept-word")


def test_run_folder_kept_while_the_unit_is_an_active_service(world: World) -> None:
    (world.bin / "systemctl").write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'*"show {UNIT}.service"*) echo LoadState=loaded; echo ActiveState=active;;\n'
        "*) echo LoadState=not-found; echo ActiveState=inactive;;\n"
        "esac\necho ControlGroup=\n"
    )
    _kept(world, "stop-not-shown")


# -- the archive is written and lasts ------------------------------------------


def test_run_folder_kept_when_a_copy_does_not_match_its_source(world: World) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    world.hook.write_text(
        "import shutil\n_real = shutil.copy2\n"
        "def _wrapped(source, target, **k):\n"
        "    found = _real(source, target, **k)\n"
        "    if str(source).endswith('only.db'):\n"
        "        open(target, 'ab').write(b'x')\n"
        "    return found\n"
        "shutil.copy2 = _wrapped\n"
    )
    said = _kept(world, "artifact changed during copy")
    assert "only.db" not in said
    assert not world.archive.exists(), "a wrong copy got the archive's name"


def _record_syncs(world: World) -> Path:
    """One line per sync: the file's number, and whether the note and run stand."""
    seen = world.base / "syncs"
    world.hook.write_text(
        "import os\n_real = os.fsync\n"
        "def _wrapped(fd):\n"
        f"    line = '%d %d %d\\n' % (os.fstat(fd).st_ino, os.path.exists({str(world.note)!r}), os.path.isdir({str(world.run)!r}))\n"
        f"    open({str(seen)!r}, 'a').write(line)\n"
        "    return _real(fd)\n"
        "os.fsync = _wrapped\n"
    )
    return seen


def _syncs(seen: Path) -> list[tuple[int, int, int]]:
    return [
        (int(a), int(b), int(c))
        for a, b, c in (line.split() for line in seen.read_text().splitlines())
    ]


def test_run_folder_ends_with_every_archived_file_synced(world: World) -> None:
    (world.run / "only.db").write_bytes(b"only copy\n")
    _reflog_commit(world, "extra.txt")
    seen = _record_syncs(world)
    _goes(world)
    synced = {number for number, _, _ in _syncs(seen)}
    files = [p for p in world.archive.rglob("*") if p.is_file()]
    assert len(files) >= 5
    for path in files:
        assert path.stat().st_ino in synced, path


def test_run_folder_ends_with_the_notes_folder_synced(world: World) -> None:
    seen = _record_syncs(world)
    _goes(world)
    folder = world.note.parent.stat().st_ino
    assert (folder, 1, 1) in _syncs(seen), "the note's folder was not synced"


# -- what the two readings compare ----------------------------------------------


@pytest.mark.parametrize("field", ["identity", "entries", "commits", "sources"])
def test_run_folder_kept_when_two_readings_differ_in_any_part(field: str) -> None:
    from omnimarket.nodes.node_remote_lane_effect.handlers.handler_retention_decision import (
        HandlerRetentionDecision,
    )
    from omnimarket.nodes.node_remote_lane_effect.models.model_retention_readings import (
        ReadingState,
    )

    first = ReadingState(
        identity=(1, 1),
        entries=(("a", "b"),),
        commits=("c",),
        sources=(("d", "e"),),
    )
    changed: Any = {
        "identity": (1, 2),
        "entries": (("a", "z"),),
        "commits": ("z",),
        "sources": (("d", "z"),),
    }[field]
    assert HandlerRetentionDecision.readings_differ(first, first) == ""
    assert (
        HandlerRetentionDecision.readings_differ(
            first, first._replace(**{field: changed})
        )
        == "changed-between-readings"
    )


# -- the typed entry ------------------------------------------------------------


def _typed(world: World, **changed: Any) -> dict[str, Any]:
    request = {
        "root": str(world.lab),
        "receipt": world.receipt,
        "ledger": world.ledger,
        "delete": True,
        **changed,
    }
    code = _PREAMBLE + (
        "\nimport json, sys\n"
        "from omnimarket.nodes.node_remote_lane_effect.handlers.handler_remote_lane_retention import HandlerRemoteLaneRetention\n"
        "from omnimarket.nodes.node_remote_lane_effect.models.model_remote_lane_retention import ModelRemoteLaneRetentionRequest\n"
        "r = ModelRemoteLaneRetentionRequest(**json.load(sys.stdin))\n"
        "print(HandlerRemoteLaneRetention().handle(r).model_dump_json())\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        input=json.dumps(request),
        env={**world.env, "PYTHONPATH": str(_SRC)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return dict(json.loads(done.stdout))


def test_run_folder_kept_by_a_refused_row_through_the_typed_entry(world: World) -> None:
    row = f"x | STATUS | worktree=kept:{world.run}/sub:why"
    world.receipt["ledger"]["lane_rows_relayed"] = {"refused": [row]}
    before = tree_state(world.run)
    result = _typed(world)
    assert result["removed"] == []
    assert result["kept"][RUN] == "kept-word"
    assert tree_state(world.run) == before


def test_run_folder_kept_by_a_refused_row_through_the_program(world: World) -> None:
    row = f"x | STATUS | worktree=kept:{world.run}/sub:why"
    world.receipt["ledger"]["lane_rows_relayed"] = {"refused": [row]}
    _kept(world, "kept-word")


def test_run_folder_kept_when_the_typed_entry_is_asked_to_list(world: World) -> None:
    before = tree_state(world.run)
    result = _typed(world, delete=False)
    assert result["removed"] == []
    assert result["kept"][RUN] == "delete-disabled"
    assert tree_state(world.run) == before
    assert os.path.isdir(world.run)
