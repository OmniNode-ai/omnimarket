# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The expected answers, written by hand before any run.

One row per case: what lies there, what the step answers, what is left on the
disk, what lies in the archive.  ``goes``: the run folder is removed.  ``stays``:
it is left untouched.  ``safe``: either, but every named commit and file must
come back out of the home and the archive when it goes.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from .run_folder_world import CLAIM, END, LANE, RUN, UNIT, World


class Kept(NamedTuple):
    commits: tuple[str, ...] = ()
    files: tuple[tuple[str, bytes], ...] = ()


class Case(NamedTuple):
    name: str
    there: str
    answer: str
    setup: Callable[[World], Kept | None]
    reason: str = ""
    note: str = ""


def _write(world: World, relative: str, data: bytes = b"unique\n") -> bytes:
    path = world.run / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return data


def _files(world: World, *relative: str) -> Kept:
    return Kept(
        files=tuple(
            (r, _write(world, r, b"only copy " + os.fsencode(r))) for r in relative
        )
    )


def _ledger(world: World, *rows: str) -> None:
    world.ledger += "".join(row + "\n" for row in rows)


def _claim(stamp: str, lane: str = LANE, run: str = RUN) -> str:
    return f"{stamp} | CLAIM | lane={lane} | run={run}"


def _closed(stamp: str, lane: str = LANE) -> str:
    return f"{END} | TERMINAL | lane={lane} | closes-CLAIM={stamp}"


def _hook(world: World, body: str, at: str = "fsync") -> None:
    """Run ``body`` once, at the step's first sync (between its two readings)."""
    indented = "".join(f"        {line}\n" for line in body.splitlines())
    world.hook.write_text(
        f"import os\n_real = os.{at}\n_done = []\n"
        "def _wrapped(*a, **k):\n"
        "    if not _done:\n"
        "        _done.append(1)\n"
        f"{indented}"
        "    return _real(*a, **k)\n"
        f"os.{at} = _wrapped\n"
    )


def _mounts(world: World, *lines: str) -> None:
    """Add lines to the mount table the program reads."""
    extra = "".join(line + "\n" for line in lines)
    world.hook.write_text(
        "import builtins, io, pathlib\n"
        "_open = io.open\n"
        "def _wrapped(file, mode='r', *a, **k):\n"
        "    if str(file).endswith('/mountinfo') and 'r' in mode:\n"
        "        with _open(file, 'rb') as real:\n"
        f"            data = real.read() + {extra!r}.encode()\n"
        "        return io.BytesIO(data) if 'b' in mode else io.StringIO(data.decode('utf-8', 'surrogateescape'))\n"
        "    return _open(file, mode, *a, **k)\n"
        "builtins.open = io.open = _wrapped\n"
    )


def _mount(point: Path, kind: str) -> str:
    return f"999 1 0:999 / {point} rw - {kind} none rw"


# -- goes ----------------------------------------------------------------------


def plain(world: World) -> None:
    return None


def ignored_database(world: World) -> Kept:
    return _files(world, "data.db")


def cache_beside_database(world: World) -> Kept:
    _write(world, "build/__pycache__/a.pyc")
    return _files(world, "build/results.db")


def environment(world: World) -> Kept:
    _write(world, ".venv/pyvenv.cfg", b"home = /usr/bin\n")
    _write(world, ".venv/.gitignore", b"*\n")
    _write(world, ".venv/lib/made-again.db")
    return _files(world, ".venv/work/saved.patch")


def environment_without_mark(world: World) -> Kept:
    _write(world, ".venv/pyvenv.cfg", b"home = /usr/bin\n")
    return _files(world, ".venv/only.db")


def odd_names(world: World) -> Kept:
    names = [
        "build/with space.db",
        "build/line\nbreak.db",
        os.fsdecode(b"build/not-text-\xff.db"),
    ]
    return _files(world, *names)


def _raw_after_clean_status(world: World, relative: str, data: bytes) -> Kept:
    _write(world, relative, data)
    assert not world.g(world.run, "status", "--porcelain"), (
        "the fixture is not clean to Git"
    )
    return Kept(files=((relative, data),))


def _filtered(world: World, relative: str) -> Kept:
    world.g(world.owner, "config", "filter.strip.clean", "sed /only-here/d")
    attributes = world.owner / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("*.cfg filter=strip\n")
    _write(world, relative, b"shared\nonly-here\n")
    world.g(world.run, "add", "-f", relative)
    world.g(world.run, "commit", "-q", "-m", "filtered")
    world.g(world.run, "push", "-q", "origin", "HEAD:refs/heads/dev")
    return _raw_after_clean_status(world, relative, b"shared\nonly-here\n")


def clean_filter(world: World) -> Kept:
    return _filtered(world, "tool.cfg")


def clean_filter_in_environment(world: World) -> Kept:
    _write(world, ".venv/pyvenv.cfg", b"home = /usr/bin\n")
    _write(world, ".venv/.gitignore", b"*\n")
    return _filtered(world, ".venv/tool.cfg")


def clean_filter_in_cache_folder(world: World) -> Kept:
    return _filtered(world, "node_modules/tool.cfg")


def line_ends(world: World) -> Kept:
    attributes = world.owner / ".git" / "info" / "attributes"
    attributes.parent.mkdir(exist_ok=True)
    attributes.write_text("notes.txt text eol=crlf\n")
    data = b"first\r\nsecond\r\n"
    (world.run / "notes.txt").write_bytes(data)
    world.g(world.run, "add", "notes.txt")
    return _raw_after_clean_status(world, "notes.txt", data)


def execute_bit(world: World) -> Kept:
    world.g(world.owner, "config", "core.fileMode", "false")
    (world.run / "src/code.py").chmod(0o755)
    return _raw_after_clean_status(world, "src/code.py", b"print('one')\n")


def outside_link(world: World) -> None:
    (world.base / "secret").write_text("not ours\n")
    (world.run / "out.link").symlink_to(world.base / "secret")
    (world.run / "gone.link").symlink_to(world.base / "nowhere")


def reflog_commit(world: World) -> Kept:
    commit = world.commit(world.run, "extra.txt", "left behind\n")
    world.g(world.run, "checkout", "-q", "--detach", world.sha)
    return Kept(commits=(commit,))


def orig_head_commit(world: World) -> Kept:
    tree = world.g(world.owner, "rev-parse", "HEAD^{tree}")
    commit = world.g(world.owner, "commit-tree", tree, "-p", world.sha, "-m", "orig")
    private = Path(world.g(world.run, "rev-parse", "--absolute-git-dir"))
    (private / "ORIG_HEAD").write_text(commit + "\n")
    return Kept(commits=(commit,))


def fetched_commit(world: World) -> Kept:
    other = world.base / "other"
    world.g(world.base, "clone", "-q", str(world.origin), str(other))
    commit = world.commit(other, "fetched.txt", "from elsewhere\n")
    world.g(world.run, "fetch", "-q", str(other), "HEAD")
    shutil.rmtree(other)
    return Kept(commits=(commit,))


def out_ref_commit(world: World) -> Kept:
    tree = world.g(world.owner, "rev-parse", "HEAD^{tree}")
    commit = world.g(world.owner, "commit-tree", tree, "-p", world.sha, "-m", "out")
    world.g(world.owner, "update-ref", f"refs/lab-run/out-{RUN}", commit)
    return Kept(commits=(commit,))


def feature_start(world: World) -> Kept:
    """The start commit lives on a feature branch whose tracking ref is stale."""
    other = world.base / "other"
    world.g(world.base, "clone", "-q", str(world.origin), str(other))
    commit = world.commit(other, "feature.txt", "feature\n")
    world.g(other, "push", "-q", "origin", "HEAD:refs/heads/feature")
    world.g(world.owner, "fetch", "-q", "origin")
    world.g(world.origin, "update-ref", "-d", "refs/heads/feature")
    _restart(world, commit)
    return Kept(commits=(commit,))


def _restart(world: World, sha: str) -> None:
    world.g(world.owner, "worktree", "remove", "--force", str(world.run))
    shutil.rmtree(world.ctx)
    world.start(sha)
    world.finish()


def other_default_owner(world: World) -> None:
    world.point_home("otherorg", world.origin)
    job = Path(world.receipt["job"]["file"])
    job.write_text(job.read_text().replace("acme/widgets", "otherorg/widgets"))
    (world.home / ".gitconfig").write_text(
        f'[url "{world.origin}"]\n\tinsteadOf = https://github.com/otherorg/widgets.git\n'
    )


def job_record_of_another_run(world: World) -> Kept:
    job = Path(world.receipt["job"]["file"])
    job.write_text(job.read_text().replace(RUN, "rlane-other"))
    return Kept(commits=(world.sha,))


def home_silent(world: World) -> Kept:
    (world.home / ".gitconfig").write_text(
        f'[url "{world.base}/no-such-home"]\n\tinsteadOf = https://github.com/acme/widgets.git\n'
    )
    return Kept(commits=(world.sha,))


def manager_knows_it_inactive(world: World) -> None:
    world.manager_says("loaded", "inactive", "")


def neighbour_process(world: World) -> None:
    near = world.lab / "runs" / (RUN + "x")
    near.mkdir()
    world.spawn(["sleep", "60"], cwd=near)


def kept_tree_elsewhere(world: World) -> None:
    elsewhere = world.base / "elsewhere"
    elsewhere.mkdir()
    world.receipt["closeout"] = [
        {"rc": 0, "tree": str(elsewhere), "cell": f"worktree=kept:{elsewhere}:dirty"}
    ]


def unrelated_external_tree(world: World) -> None:
    other = world.registry / "omni_worktrees" / LANE / "widgets"
    other.parent.mkdir(parents=True)
    world.g(world.owner, "worktree", "add", "-q", "--detach", str(other), world.sha)


def closeout_absent(world: World) -> None:
    del world.receipt["closeout"]


def both_in_memory(world: World) -> None:
    _mounts(world, _mount(world.base, "tmpfs"))


GOES = [
    Case("plain_good_end", "launcher's own files, clean worktree", "removed", plain),
    Case(
        "ignored_database",
        "ignored database outside any environment",
        "removed",
        ignored_database,
    ),
    Case(
        "cache_beside_database",
        "ignored folder with a cache and a database",
        "removed",
        cache_beside_database,
    ),
    Case(
        "environment_with_patch",
        "environment with mark, a patch inside",
        "removed",
        environment,
    ),
    Case(
        "environment_without_mark",
        "pyvenv.cfg without its maker's mark",
        "removed",
        environment_without_mark,
    ),
    Case(
        "odd_names",
        "names with a space, a line break, non-text bytes",
        "removed",
        odd_names,
    ),
    Case(
        "clean_filter",
        "tracked file whose clean filter strips a line",
        "removed",
        clean_filter,
    ),
    Case(
        "clean_filter_in_environment",
        "the same inside an environment",
        "removed",
        clean_filter_in_environment,
    ),
    Case(
        "clean_filter_in_cache_folder",
        "the same inside node_modules",
        "removed",
        clean_filter_in_cache_folder,
    ),
    Case(
        "line_end_attribute",
        "tracked file with CRLF bytes by attribute",
        "removed",
        line_ends,
    ),
    Case(
        "changed_execute_bit",
        "execute bit changed, Git ignores modes",
        "removed",
        execute_bit,
    ),
    Case(
        "links_out_and_dangling",
        "ignored links to outside and to nothing",
        "removed",
        outside_link,
    ),
    Case(
        "commit_only_in_reflog",
        "commit left by a checkout back",
        "removed",
        reflog_commit,
    ),
    Case(
        "commit_only_in_orig_head",
        "commit named only by ORIG_HEAD",
        "removed",
        orig_head_commit,
    ),
    Case(
        "commit_only_in_fetch_head",
        "commit fetched from a repository now gone",
        "removed",
        fetched_commit,
    ),
    Case(
        "commit_only_on_out_ref",
        "commit reached only through the run's out- ref",
        "removed",
        out_ref_commit,
    ),
    Case(
        "start_on_stale_feature_branch",
        "clean detached HEAD reached only by a stale tracking ref",
        "removed",
        feature_start,
    ),
    Case(
        "owner_other_than_default",
        "the job record names another owner",
        "removed",
        other_default_owner,
    ),
    Case(
        "job_record_of_another_run",
        "job record that does not match",
        "removed, bundle whole",
        job_record_of_another_run,
    ),
    Case(
        "home_not_answering",
        "the home does not answer",
        "removed, bundle whole",
        home_silent,
    ),
    Case(
        "unit_known_and_inactive",
        "manager knows the unit, inactive",
        "removed",
        manager_knows_it_inactive,
    ),
    Case(
        "process_in_neighbour",
        "process in a folder whose name begins alike",
        "removed",
        neighbour_process,
    ),
    Case(
        "kept_tree_elsewhere",
        "closeout kept a tree outside the run",
        "removed",
        kept_tree_elsewhere,
    ),
    Case(
        "unrelated_external_tree",
        "a lane tree with no link into the run",
        "removed",
        unrelated_external_tree,
    ),
    Case(
        "closeout_absent",
        "no closeout and no closeout error",
        "removed",
        closeout_absent,
    ),
    Case(
        "run_and_archive_in_memory",
        "everything on a memory filesystem",
        "removed",
        both_in_memory,
        note="archive-in-memory",
    ),
]


# -- stays ----------------------------------------------------------------------


def claim_open(world: World) -> None:
    world.ledger = _claim(CLAIM) + "\n"


def earlier_claim_open(world: World) -> None:
    _ledger(world, _claim("2026-10-22T00:00:00Z"))


def child_claim_open(world: World) -> None:
    _ledger(world, _claim("2026-10-23T00:30:00Z"))


def two_claims_one_stamp(world: World) -> None:
    _ledger(world, _claim(CLAIM))


def foreign_claim_on_run(world: World) -> None:
    _ledger(
        world,
        _claim("2026-10-23T00:10:00Z", lane="lane-two"),
        _closed("2026-10-23T00:10:00Z", "lane-two"),
    )


def newer_claim_missing(world: World) -> None:
    world.receipt["ledger"]["claim"] = "2026-10-23T00:40:00Z"


def other_run_named_out(world: World) -> None:
    _ledger(
        world,
        _claim("2026-10-22T00:00:00Z", "lane-two", "out-" + RUN),
        _closed("2026-10-22T00:00:00Z", "lane-two"),
    )


def other_run_named_ctx(world: World) -> None:
    _ledger(
        world,
        _claim("2026-10-22T00:00:00Z", "lane-two", RUN + ".ctx"),
        _closed("2026-10-22T00:00:00Z", "lane-two"),
    )


def tracked_change(world: World) -> None:
    (world.run / "notes.txt").write_text("changed\n")


def untracked_file(world: World) -> None:
    _write(world, "draft.txt")


def unpushed_head(world: World) -> None:
    world.commit(world.run, "extra.txt", "unpushed\n")


def nested_clone(world: World) -> None:
    world.g(
        world.base,
        "clone",
        "-q",
        str(world.origin),
        str(world.run / "build" / "nested"),
    )


def nested_linked_worktree(world: World) -> None:
    world.g(
        world.owner,
        "worktree",
        "add",
        "-q",
        "--detach",
        str(world.run / "build" / "linked"),
        world.sha,
    )
    _write(world, "build/linked/only.db")


def uninitialised_submodule(world: World) -> None:
    world.g(
        world.run, "update-index", "--add", "--cacheinfo", f"160000,{world.sha},sub"
    )
    world.g(world.run, "commit", "-q", "-m", "sub")
    world.g(world.run, "push", "-q", "origin", "HEAD:refs/heads/dev")
    _write(world, "sub/only.db")


def git_link_set_aside(world: World) -> None:
    (world.run / ".git").rename(world.run / "git-link.aside")


def scratch_folder(world: World) -> None:
    world.g(world.owner, "worktree", "remove", "--force", str(world.run))
    world.run.mkdir()
    _write(world, "work.txt")
    del world.receipt["repo"]
    del world.receipt["clone"]


def _private(world: World) -> Path:
    return Path(world.g(world.run, "rev-parse", "--absolute-git-dir"))


def registration_older_than_start(world: World) -> None:
    moment = os.stat(world.ctx / "prompt.txt").st_mtime_ns + 10**9
    os.utime(_private(world) / "gitdir", ns=(moment, moment))


def registration_of_another_path(world: World) -> None:
    link = _private(world) / "gitdir"
    moment = os.stat(link).st_mtime_ns
    link.write_text(f"{world.base}/elsewhere/.git\n")
    os.utime(link, ns=(moment, moment))


def registered_again_after_end(world: World) -> None:
    moment = os.stat(world.ctx / "run.rc").st_mtime_ns + 10**9
    os.utime(_private(world) / "gitdir", ns=(moment, moment))


def _copy(world: World) -> Path:
    return world.ctx / "ledger" / "ledger-rows.md"


def copy_missing(world: World) -> None:
    _copy(world).unlink()


def copy_without_row(world: World) -> None:
    moment = os.stat(_copy(world)).st_mtime_ns
    _copy(world).write_text("nothing\n")
    os.utime(_copy(world), ns=(moment, moment))


def copy_replaced_by_later_start(world: World) -> None:
    _copy(world).write_text(_claim("2026-10-23T02:00:00Z") + "\n")


def copy_with_second_claim(world: World) -> None:
    moment = os.stat(_copy(world)).st_mtime_ns
    _copy(world).write_text(
        _claim(CLAIM) + "\n" + _claim("2026-10-22T00:00:00Z") + "\n"
    )
    os.utime(_copy(world), ns=(moment, moment))


def equal_times(world: World) -> None:
    moment = os.stat(_copy(world)).st_mtime_ns
    os.utime(world.ctx / "prompt.txt", ns=(moment, moment))


def restart_without_new_copy(world: World) -> None:
    moment = os.stat(world.ctx / "run.rc").st_mtime_ns - 1000
    os.utime(world.ctx / "prompt.txt", ns=(moment, moment))


def no_exit_file(world: World) -> None:
    (world.ctx / "run.rc").unlink()


def engine_not_run(world: World) -> None:
    del world.receipt["engine_rc"]


def setup_failed(world: World) -> None:
    world.receipt["setup_rc"] = 1


def assume_unchanged(world: World) -> None:
    world.g(world.run, "update-index", "--assume-unchanged", "notes.txt")
    (world.run / "notes.txt").write_text("hidden change\n")


def skip_worktree(world: World) -> None:
    world.g(world.run, "update-index", "--skip-worktree", "notes.txt")
    (world.run / "notes.txt").write_text("hidden change\n")


def link_in_place_of_file(world: World) -> None:
    (world.run / "notes.txt").unlink()
    (world.run / "notes.txt").symlink_to("run.sh")


def pipe_entry(world: World) -> None:
    os.mkfifo(world.run / "pipe.db")


def socket_entry(world: World) -> None:
    sock = socket.socket(socket.AF_UNIX)
    here = os.getcwd()
    os.chdir(world.run)
    try:
        sock.bind("s.db")
    finally:
        os.chdir(here)
        sock.close()


def unreadable_folder(world: World) -> None:
    _write(world, "build/closed/only.db")
    (world.run / "build/closed").chmod(0)


def unreadable_ignored_file(world: World) -> None:
    _write(world, "only.db")
    (world.run / "only.db").chmod(0)


def _private_entry(relative: str) -> Callable[[World], None]:
    def setup(world: World) -> None:
        path = _private(world) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(world.sha + "\n")

    return setup


def replace_ref(world: World) -> None:
    tree = world.g(world.owner, "rev-parse", "HEAD^{tree}")
    other = world.g(world.owner, "commit-tree", tree, "-m", "other")
    world.g(world.owner, "replace", world.sha, other)


def grafts_file(world: World) -> None:
    (world.owner / ".git/info/grafts").write_text(world.sha + "\n")


def shallow_owner(world: World) -> None:
    (world.owner / ".git/shallow").write_text(world.sha + "\n")


def reflog_missing(world: World) -> None:
    (_private(world) / "logs/HEAD").unlink()


def other_owner_repository(world: World) -> None:
    other = world.registry / "other"
    world.g(world.base, "clone", "-q", str(world.origin), str(other))
    world.receipt["clone"] = str(other)


def _inside_run(world: World) -> Path:
    folder = world.run / "build"
    folder.mkdir(exist_ok=True)
    (folder / "data.db").write_bytes(b"x" * 4096)
    return folder


def process_cwd(world: World) -> None:
    world.spawn(["sleep", "60"], cwd=_inside_run(world))


def process_program(world: World) -> None:
    program = _inside_run(world) / "nap.db"
    shutil.copy2(shutil.which("sleep") or "/bin/sleep", program)
    world.spawn([str(program), "60"])


# Maps a file and keeps neither a descriptor on it nor its path in the command
# line or the environment, so only the mapping table can show the use.
_MAP_ONLY = """
import ctypes, os, sys, time
libc = ctypes.CDLL(None)
libc.mmap.restype = ctypes.c_void_p
libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t] + [ctypes.c_int] * 3 + [
    ctypes.c_long
]
descriptor = os.open(sys.stdin.readline().rstrip(), os.O_RDONLY)
libc.mmap(None, 4096, 1, 1, descriptor, 0)
os.close(descriptor)
time.sleep(60)
"""


def process_mapped(world: World) -> None:
    data = _inside_run(world) / "data.db"
    proc = world.spawn(["python3", "-c", _MAP_ONLY], stdin=subprocess.PIPE)
    assert proc.stdin is not None
    proc.stdin.write(f"{data}\n".encode())
    proc.stdin.close()
    deadline = time.monotonic() + 30
    while str(data) not in Path(f"/proc/{proc.pid}/maps").read_text():
        assert time.monotonic() < deadline, "the mapping never appeared"
        time.sleep(0.05)


def process_open_file(world: World) -> None:
    with (_inside_run(world) / "data.db").open("rb") as handle:
        world.spawn(["sleep", "60"], stdin=handle)


def process_argument(world: World) -> None:
    world.spawn(
        ["python3", "-c", "import time; time.sleep(60)", str(_inside_run(world))]
    )


def process_environment(world: World) -> None:
    world.spawn(["sleep", "60"], extra_env={"WHERE": str(_inside_run(world))})


def mount_inside(world: World) -> None:
    (world.run / "build").mkdir()
    _mounts(world, _mount(world.run / "build", "ext4"))


def mount_table_unreadable(world: World) -> None:
    world.hook.write_text(
        "import builtins, io\n_open = io.open\n"
        "def _wrapped(file, *a, **k):\n"
        "    if str(file).endswith('/mountinfo'):\n"
        "        raise PermissionError(13, 'no', str(file))\n"
        "    return _open(file, *a, **k)\n"
        "builtins.open = io.open = _wrapped\n"
    )


def process_table_unreadable(world: World) -> None:
    world.hook.write_text(
        "import os\n_l = os.listdir\n"
        "def _wrapped(path='.'):\n"
        "    if str(path) == '/proc':\n"
        "        raise PermissionError(13, 'no', '/proc')\n"
        "    return _l(path)\n"
        "os.listdir = _wrapped\n_s = os.scandir\n"
        "def _scan(path='.'):\n"
        "    if str(path) == '/proc':\n"
        "        raise PermissionError(13, 'no', '/proc')\n"
        "    return _s(path)\n"
        "os.scandir = _scan\n"
    )


def link_in_reports_path(world: World) -> None:
    (world.base / "moved").mkdir()
    (world.lab / "reports").symlink_to(world.base / "moved")


def manager_silent(world: World) -> None:
    world.manager.unlink()


def unit_still_active(world: World) -> None:
    world.manager_says("loaded", "active", "")


def collected_without_end(world: World) -> None:
    del world.receipt["guard"]["end"]


def cgroup_holds_processes(world: World) -> None:
    group = Path("/proc/self/cgroup").read_text().splitlines()[0].split(":", 2)[2]
    world.manager_says("loaded", "inactive", group)


def tagged_in_environment(world: World) -> None:
    world.spawn(["sleep", "60"], extra_env={"ONEX_LANE_GUARD": UNIT})


def tagged_in_command_line(world: World) -> None:
    world.spawn(
        ["python3", "-c", "import time; time.sleep(60)", f"ONEX_LANE_GUARD={UNIT}"]
    )


def kept_in_closeout(world: World) -> None:
    world.receipt["closeout"] = [
        {"rc": 0, "tree": str(world.run), "cell": f"worktree=kept:{world.run}:dirty"}
    ]


def closeout_row_failed(world: World) -> None:
    world.receipt["closeout"] = [{"rc": 1, "tree": "/nowhere", "cell": ""}]


def closeout_errored(world: World) -> None:
    world.receipt["closeout_error"] = "ssh rc=255"


def _kept_row(world: World, lane: str = LANE) -> str:
    return f"{END} | STATUS | lane={lane} | worktree=kept:{world.run}/build:dirty"


def kept_in_status_row(world: World) -> None:
    _ledger(world, _kept_row(world))


def kept_in_foreign_status(world: World) -> None:
    _ledger(world, _kept_row(world, "lane-two"))


def kept_in_refused_row(world: World) -> None:
    world.receipt["ledger"]["lane_rows_relayed"] = {
        "refused": [{"row": _kept_row(world), "why": "refused"}]
    }


def kept_in_outbox(world: World) -> None:
    (world.ctx / "ledger-outbox.rows").write_text(_kept_row(world) + "\n")


def outbox_unreadable(world: World) -> None:
    (world.ctx / "ledger-outbox.rows").write_text("x\n")
    (world.ctx / "ledger-outbox.rows").chmod(0)


def external_tree_leans(world: World) -> None:
    other = world.registry / "omni_worktrees" / LANE / "widgets"
    other.mkdir(parents=True)
    (world.run / "build").mkdir()
    (other / "store.link").symlink_to(world.run / "build")


def removal_began(world: World) -> None:
    world.note.parent.mkdir(parents=True)
    world.note.write_text("")


def archive_in_memory(world: World) -> None:
    (world.lab / "reports").mkdir()
    _mounts(world, _mount(world.lab / "reports", "tmpfs"))


def memory_run_disk_owner(world: World) -> None:
    _mounts(world, _mount(world.lab, "tmpfs"))


def process_appears_between(world: World) -> None:
    _hook(
        world,
        "import subprocess\n"
        f"subprocess.Popen(['sleep', '60'], cwd={str(world.run / 'src')!r}, stdout=subprocess.DEVNULL)\n"
        "import time; time.sleep(0.3)",
    )


def file_changes_between(world: World) -> None:
    _hook(world, f"open({str(world.run / 'notes.txt')!r}, 'a').write('late\\n')")


def patch_appears_between(world: World) -> None:
    _hook(world, f"open({str(world.run / 'late.patch')!r}, 'w').write('late\\n')")


def folder_replaced_between(world: World) -> None:
    run, aside = str(world.run), str(world.base / "aside")
    _hook(
        world,
        f"import shutil\nos.rename({run!r}, {aside!r})\nshutil.copytree({aside!r}, {run!r}, symlinks=True)",
    )


def pruned_between(world: World) -> None:
    _hook(world, f"import shutil\nshutil.rmtree({str(_private(world))!r})")


def partial_archive(world: World) -> None:
    (world.archive / "files").mkdir(parents=True)


def delete_false(world: World) -> None:
    _write(world, "only.db")
    world.delete = False


STAYS = [
    Case("claim_open", "CLAIM without TERMINAL", "kept", claim_open),
    Case(
        "earlier_claim_open",
        "earlier unclosed run of the same lane, later one closed",
        "kept",
        earlier_claim_open,
    ),
    Case(
        "child_claim_open",
        "child CLAIM with the same run id, open",
        "kept",
        child_claim_open,
    ),
    Case(
        "two_claims_one_stamp",
        "two CLAIMs, one stamp, one TERMINAL",
        "kept",
        two_claims_one_stamp,
    ),
    Case(
        "foreign_claim",
        "CLAIM of another lane on this run id",
        "kept",
        foreign_claim_on_run,
    ),
    Case(
        "newer_claim_not_in_record",
        "old closed CLAIM, receipt names a newer one",
        "kept",
        newer_claim_missing,
    ),
    Case(
        "name_clash_out", "another run is named out-<run>", "kept", other_run_named_out
    ),
    Case(
        "name_clash_ctx", "another run is named <run>.ctx", "kept", other_run_named_ctx
    ),
    Case("tracked_change", "uncommitted change", "kept", tracked_change),
    Case("untracked_file", "untracked file", "kept", untracked_file),
    Case("unpushed_head", "unpushed commit on HEAD", "kept", unpushed_head),
    Case(
        "nested_clone", "clean nested clone", "kept", nested_clone, "nested-repository"
    ),
    Case(
        "nested_linked_worktree",
        "nested worktree, store elsewhere",
        "kept",
        nested_linked_worktree,
        "nested-repository",
    ),
    Case(
        "uninitialised_submodule",
        "gitlink folder with a database and no .git",
        "kept",
        uninitialised_submodule,
        "nested-repository",
    ),
    Case(
        "git_link_set_aside",
        "no .git although the receipt names a repository",
        "kept",
        git_link_set_aside,
    ),
    Case(
        "scratch_folder",
        "folder made without a registration",
        "kept",
        scratch_folder,
        "no-creation-proof",
    ),
    Case(
        "registration_newer_than_prompt",
        "registration not older than prompt",
        "kept",
        registration_older_than_start,
        "start-not-shown",
    ),
    Case(
        "registration_of_another_path",
        "registration names another path",
        "kept",
        registration_of_another_path,
    ),
    Case(
        "registered_again_after_end",
        "replacement worktree after the end",
        "kept",
        registered_again_after_end,
        "start-not-shown",
    ),
    Case(
        "record_copy_missing", "no record copy", "kept", copy_missing, "start-not-shown"
    ),
    Case(
        "record_copy_without_row",
        "record copy without the CLAIM row",
        "kept",
        copy_without_row,
        "start-not-shown",
    ),
    Case(
        "record_copy_of_later_start",
        "record copy replaced by a later start",
        "kept",
        copy_replaced_by_later_start,
        "start-not-shown",
    ),
    Case(
        "record_copy_second_claim",
        "second CLAIM with this run id in the copy",
        "kept",
        copy_with_second_claim,
        "start-not-shown",
    ),
    Case(
        "equal_times",
        "prompt and record copy at one instant",
        "kept",
        equal_times,
        "start-not-shown",
    ),
    Case(
        "restart_without_new_copy",
        "later prompt over the old record copy",
        "kept",
        restart_without_new_copy,
        "start-not-shown",
    ),
    Case(
        "no_exit_file",
        "attached run without run.rc",
        "kept",
        no_exit_file,
        "start-not-shown",
    ),
    Case("engine_not_shown", "no engine_rc", "kept", engine_not_run),
    Case("setup_failed", "setup error on the receipt", "kept", setup_failed),
    Case(
        "assume_unchanged",
        "change hidden by assume-unchanged",
        "kept",
        assume_unchanged,
        "hidden-index-flags",
    ),
    Case(
        "skip_worktree",
        "change hidden by skip-worktree",
        "kept",
        skip_worktree,
        "hidden-index-flags",
    ),
    Case(
        "link_in_place_of_file",
        "tracked file replaced by a link",
        "kept",
        link_in_place_of_file,
    ),
    Case("a_pipe", "a named pipe", "kept", pipe_entry),
    Case("a_socket", "a socket", "kept", socket_entry),
    Case(
        "unreadable_folder", "a folder that cannot be listed", "kept", unreadable_folder
    ),
    Case(
        "unreadable_ignored_file",
        "an ignored file that cannot be read",
        "kept",
        unreadable_ignored_file,
    ),
    *[
        Case(
            f"private_{n.replace('/', '_')}",
            f"{n} in the private Git folder",
            "kept",
            _private_entry(n),
            "private-git-state",
        )
        for n in (
            "refs/worktree/saved",
            "refs/bisect/bad",
            "refs/rewritten/onto",
            "MERGE_HEAD",
            "rebase-merge/head",
            "CHERRY_PICK_HEAD",
            "BISECT_LOG",
            "index.lock",
            "config.worktree",
            "modules/sub/HEAD",
            "something-unknown",
        )
    ],
    Case(
        "replace_ref",
        "a ref under refs/replace",
        "kept",
        replace_ref,
        "history-substituted",
    ),
    Case(
        "grafts_file",
        "a grafts file with a line",
        "kept",
        grafts_file,
        "history-substituted",
    ),
    Case(
        "shallow_owner",
        "shallow owner repository",
        "kept",
        shallow_owner,
        "commits-not-safe",
    ),
    Case(
        "reflog_missing",
        "HEAD reflog missing",
        "kept",
        reflog_missing,
        "commits-not-safe",
    ),
    Case(
        "other_owner_repository",
        "common directory is not the receipt's owner",
        "kept",
        other_owner_repository,
    ),
    Case(
        "process_working_directory",
        "a process with its directory inside",
        "kept",
        process_cwd,
    ),
    Case("process_program", "a program running from inside", "kept", process_program),
    Case("process_mapped_file", "a file inside, mapped", "kept", process_mapped),
    Case("process_open_file", "a file inside, open", "kept", process_open_file),
    Case(
        "process_argument", "an argument naming a path inside", "kept", process_argument
    ),
    Case(
        "process_environment",
        "an environment value naming a path inside",
        "kept",
        process_environment,
    ),
    Case("mount_inside", "a mount point below the run", "kept", mount_inside),
    Case(
        "mount_table_unreadable",
        "the mount table cannot be read",
        "kept",
        mount_table_unreadable,
    ),
    Case(
        "process_table_unreadable",
        "the process table cannot be read",
        "kept",
        process_table_unreadable,
    ),
    Case(
        "link_in_reports_path",
        "a link in the archive's path",
        "kept",
        link_in_reports_path,
    ),
    Case(
        "manager_not_answering",
        "the user manager does not answer",
        "kept",
        manager_silent,
        "stop-not-shown",
    ),
    Case(
        "unit_still_active",
        "the unit is active",
        "kept",
        unit_still_active,
        "stop-not-shown",
    ),
    Case(
        "collected_without_end",
        "unit unknown and no guard.end",
        "kept",
        collected_without_end,
        "stop-not-shown",
    ),
    Case(
        "cgroup_holds_processes",
        "the unit's cgroup holds processes",
        "kept",
        cgroup_holds_processes,
        "stop-not-shown",
    ),
    Case(
        "tagged_in_environment",
        "a process outside with the unit's tag",
        "kept",
        tagged_in_environment,
        "stop-not-shown",
    ),
    Case(
        "tagged_in_command_line",
        "the tag only in a command line",
        "kept",
        tagged_in_command_line,
        "stop-not-shown",
    ),
    Case(
        "kept_tree_in_closeout",
        "closeout kept a tree inside the run",
        "kept",
        kept_in_closeout,
    ),
    Case(
        "closeout_row_failed", "a closeout row that failed", "kept", closeout_row_failed
    ),
    Case("closeout_error", "a closeout error", "kept", closeout_errored),
    Case(
        "kept_in_status_row",
        "a STATUS row alone carries the kept cell",
        "kept",
        kept_in_status_row,
    ),
    Case(
        "kept_in_foreign_status",
        "another lane's STATUS names a tree inside",
        "kept",
        kept_in_foreign_status,
    ),
    Case(
        "kept_in_refused_row",
        "a refused STATUS in the receipt",
        "kept",
        kept_in_refused_row,
    ),
    Case("kept_in_outbox", "the word only in the outbox", "kept", kept_in_outbox),
    Case("outbox_unreadable", "the outbox cannot be read", "kept", outbox_unreadable),
    Case(
        "external_tree_leans",
        "a lane tree links into the run",
        "kept",
        external_tree_leans,
        "leaned-on",
    ),
    Case(
        "removal_began_before",
        "the note of a begun removal is there",
        "kept",
        removal_began,
        "remainder",
    ),
    Case(
        "archive_in_memory",
        "archive in memory for a folder on a drive",
        "kept",
        archive_in_memory,
        "archive-in-memory",
    ),
    Case(
        "run_in_memory_owner_on_disk",
        "run and archive in memory, owner on a drive",
        "kept",
        memory_run_disk_owner,
        "archive-in-memory",
    ),
    Case(
        "process_appears_between_readings",
        "a process enters after the first reading",
        "kept",
        process_appears_between,
    ),
    Case(
        "file_changes_between_readings",
        "a tracked file changes after the first reading",
        "kept",
        file_changes_between,
    ),
    Case(
        "patch_appears_between_readings",
        "a patch appears after the first reading",
        "kept",
        patch_appears_between,
    ),
    Case(
        "folder_replaced_between_readings",
        "the folder is replaced between readings",
        "kept",
        folder_replaced_between,
    ),
    Case(
        "registration_pruned_between_readings",
        "another job prunes between readings",
        "kept",
        pruned_between,
    ),
    Case(
        "earlier_incomplete_archive",
        "an earlier, incomplete archive",
        "kept",
        partial_archive,
    ),
    Case(
        "delete_false", "removal not asked for", "listed, nothing changes", delete_false
    ),
]


# -- safe either way ------------------------------------------------------------


def explicit_start_only_here(world: World) -> Kept:
    tree = world.g(world.owner, "rev-parse", "HEAD^{tree}")
    commit = world.g(
        world.owner, "commit-tree", tree, "-p", world.sha, "-m", "local start"
    )
    _restart(world, commit)
    return Kept(commits=(commit,))


def tracking_ref_advanced_locally(world: World) -> Kept:
    kept = explicit_start_only_here(world)
    world.g(world.owner, "update-ref", "refs/remotes/origin/dev", kept.commits[0])
    return kept


def tip_has_unpublished_parent(world: World) -> Kept:
    kept = tracking_ref_advanced_locally(world)
    world.g(world.owner, "replace", "--graft", world.sha, kept.commits[0])
    return kept


SAFE = [
    Case(
        "start_only_in_host_clone",
        "start commit with no ref",
        "kept, or removed and recoverable",
        explicit_start_only_here,
    ),
    Case(
        "tracking_ref_advanced_locally",
        "default tracking ref holds an unpublished commit",
        "kept, or removed and recoverable",
        tracking_ref_advanced_locally,
    ),
    Case(
        "tip_given_unpublished_parent",
        "default tip replaced locally",
        "kept, or removed and recoverable",
        tip_has_unpublished_parent,
    ),
]


def table() -> str:
    rows: list[str] = ["case\tlies there\tanswers\ton disk\tin the archive\treason"]
    for group, cases in (("goes", GOES), ("stays", STAYS), ("safe", SAFE)):
        disk = {
            "goes": "run folder gone, context folder and owner unchanged",
            "stays": "everything unchanged",
            "safe": "unchanged, or gone",
        }[group]
        held = {
            "goes": "receipt, result, every file not equal to HEAD, bundle where the home vouches for nothing",
            "stays": "not asked",
            "safe": "bundle when removed",
        }[group]
        rows += [
            f"{c.name}\t{c.there}\t{c.answer}\t{disk}\t{held}\t{c.reason or c.note}"
            for c in cases
        ]
    return "\n".join(rows) + "\n"
