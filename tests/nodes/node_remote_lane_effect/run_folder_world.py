# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scratch lab host for the run folder checks.

Everything is made under the test's own folder: a home repository, the owner
clone, a lab root named lab-run, the files a launcher leaves for one ended run,
and a stand-in user manager.  The step is exercised as the complete generated
program, fed to a shell on stdin.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sysconfig
import time
import venv
from pathlib import Path
from typing import Any

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

LANE = "lane-one"
RUN = "rlane-one-abc123"
CLAIM = "2026-10-23T00:00:00Z"
END = "2026-10-23T01:00:00Z"
UNIT = "onexlane-lane-one-abc123"
HOME_URL = "https://github.com/{owner}/widgets.git"

# The stand-in process table: the program under test sees only the processes that
# carry this world's mark, so the checks do not depend on the machine's own.
_PREAMBLE = """
import os as _os
_listdir, _scandir = _os.listdir, _os.scandir
_really_open = open
def _mine(name):
    if not name.isdigit():
        return True
    try:
        with _really_open("/proc/" + name + "/environ", "rb") as handle:
            return _os.fsencode("RUN_FOLDER_VIEW=" + _os.environ["RUN_FOLDER_VIEW"]) in handle.read()
    except OSError:
        return False
def _view(path="."):
    found = _listdir(path)
    return [n for n in found if _mine(n)] if str(path) == "/proc" else found
class _Scan:
    def __init__(self, entries):
        self.entries = entries
    def __iter__(self):
        return iter(self.entries)
    def __next__(self):
        return next(iter(self.entries))
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        return False
    def close(self):
        pass
def _scan(path="."):
    if str(path) != "/proc":
        return _scandir(path)
    with _scandir(path) as listing:
        return _Scan([e for e in listing if _mine(e.name)])
_os.listdir, _os.scandir = _view, _scan
_hook = _os.environ.get("RUN_FOLDER_HOOK")
if _hook and _os.path.exists(_hook):
    with open(_hook) as handle:
        exec(compile(handle.read(), _hook, "exec"), {})
"""


def git(where: Path, *args: str, env: dict[str, str] | None = None) -> str:
    done = subprocess.run(
        ["git", "-C", str(where), *args],
        env=scrub_git_location_env(env or os.environ),
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return done.stdout.strip()


def tree_state(folder: Path) -> dict[str, tuple[int, str]]:
    """Every entry below ``folder``: mode, and digest, link text or kind."""
    found: dict[str, tuple[int, str]] = {}
    if not os.path.lexists(folder):
        return found
    for directory, names, files in os.walk(folder):
        for name in names + files:
            path = Path(directory, name)
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                value = os.readlink(path)
            elif stat.S_ISREG(info.st_mode) and os.access(path, os.R_OK):
                value = hashlib.sha256(path.read_bytes()).hexdigest()
            else:
                value = "-"
            found[os.path.relpath(path, folder)] = (info.st_mode, value)
    return found


class World:
    def __init__(self, base: Path) -> None:
        self.base = base
        self.home = base / "home"
        self.bin = base / "bin"
        self.origin = base / "origin.git"
        self.registry = base / "registry"
        self.owner = self.registry / "widgets"
        self.lab = base / "lab-run"
        self.run = self.lab / "runs" / RUN
        self.ctx = self.lab / "runs" / (RUN + ".ctx")
        self.archive = self.lab / "reports" / LANE / RUN
        self.note = self.lab / "reports" / LANE / (RUN + ".removal-begun")
        self.hook = base / "hook.py"
        self.manager = base / "manager.txt"
        self.processes: list[subprocess.Popen[bytes]] = []
        self.env = {
            "PATH": f"{self.bin}:/usr/local/bin:/usr/bin:/bin",
            "HOME": str(self.home),
            # The registry root of the run: the host's own setting, and the
            # folder that holds the receipt's clone.
            "OMNI_HOME": str(self.registry),
            "TMPDIR": str(base),
            "RUN_FOLDER_VIEW": hashlib.sha256(str(base).encode()).hexdigest()[:16],
            "RUN_FOLDER_HOOK": str(self.hook),
            "GIT_AUTHOR_NAME": "Check",
            "GIT_AUTHOR_EMAIL": "check@example.com",
            "GIT_COMMITTER_NAME": "Check",
            "GIT_COMMITTER_EMAIL": "check@example.com",
        }
        self.delete = True
        self.ledger = (
            f"{CLAIM} | CLAIM | lane={LANE} | run={RUN}\n"
            f"{END} | TERMINAL | lane={LANE} | closes-CLAIM={CLAIM}\n"
        )
        self.receipt: dict[str, Any] = {}
        self.sha = ""

    # -- building the good end -------------------------------------------------

    def g(self, where: Path, *args: str) -> str:
        return git(where, *args, env={**os.environ, **self.env})

    def commit(self, where: Path, name: str, content: str, message: str = "c") -> str:
        (where / name).parent.mkdir(parents=True, exist_ok=True)
        (where / name).write_text(content)
        self.g(where, "add", "-f", name)
        self.g(where, "commit", "-q", "-m", message)
        return self.g(where, "rev-parse", "HEAD")

    def seed(self) -> None:
        for folder in (self.home, self.bin, self.registry, self.lab / "runs"):
            folder.mkdir(parents=True, exist_ok=True)
        self.point_home("acme", self.origin)
        seed = self.base / "seed"
        self.g(self.base, "init", "-q", "--initial-branch=dev", str(seed))
        self.commit(seed, "src/code.py", "print('one')\n")
        self.commit(seed, "notes.txt", "first\nsecond\n")
        (seed / "run.sh").write_text("#!/bin/sh\n")
        (seed / "run.sh").chmod(0o755)
        self.g(seed, "add", "run.sh")
        self.commit(seed, ".gitignore", "*.db\nbuild/\n.venv/\n*.patch\n*.link\n")
        self.g(self.base, "clone", "-q", "--bare", str(seed), str(self.origin))
        self.g(self.base, "clone", "-q", str(self.origin), str(self.owner))
        self.sha = self.g(self.owner, "rev-parse", "HEAD")
        systemctl = self.bin / "systemctl"
        systemctl.write_text(
            f'#!/bin/sh\n[ -f "{self.manager}" ] || exit 1\ncat "{self.manager}"\n'
        )
        systemctl.chmod(0o755)
        self.manager_says("not-found", "inactive", "")

    def point_home(self, owner: str, repository: Path) -> None:
        url = HOME_URL.format(owner=owner)
        with (self.home / ".gitconfig").open("a") as handle:
            handle.write(f'[url "{repository}"]\n\tinsteadOf = {url}\n')

    def manager_says(self, load: str, active: str, group: str) -> None:
        self.manager.write_text(
            f"LoadState={load}\nActiveState={active}\nControlGroup={group}\n"
        )

    def start(self, sha: str | None = None) -> None:
        """The launcher's own commands, in its order, inside one second."""
        sha = sha or self.sha
        script = (
            'mkdir -p "$C" || exit 70\n'
            'printf "%s\\n" "$R" > "$C/repository" || exit 70\n'
            f'git -C "$R" worktree add --detach -q "$W" {sha} || exit 70\n'
        )
        subprocess.run(
            ["/bin/sh", "-c", script],
            env={
                **self.env,
                "R": str(self.owner),
                "W": str(self.run),
                "C": str(self.ctx),
            },
            check=True,
            capture_output=True,
            timeout=60,
        )
        time.sleep(0.02)
        (self.ctx / "prompt.txt").write_text("the brief\n")
        time.sleep(0.02)
        (self.ctx / "ledger").mkdir()
        (self.ctx / "ledger" / "ledger-rows.md").write_text(
            f"{CLAIM} | CLAIM | lane={LANE} | run={RUN}\n"
        )
        job = self.base / "launcher" / f"{RUN}.job.json"
        job.parent.mkdir(exist_ok=True)
        job.write_text(
            json.dumps(
                {
                    "spec": {"job_id": "lj-1", "repo": "acme/widgets", "ref": sha},
                    "lane": LANE,
                    "run_id": RUN,
                }
            )
        )
        self.receipt = {
            "run_id": RUN,
            "lane": LANE,
            "final": True,
            "status": "done",
            "ended_at": END,
            "engine_rc": 0,
            "result": "LANE_RESULT outcome=done",
            "clone": str(self.owner),
            "repo": {"repo": "widgets", "sha": sha},
            "job": {"job_id": "lj-1", "file": str(job)},
            "ledger": {"claim": CLAIM},
            "guard": {"unit": UNIT, "end": {"exit": 0}},
            "closeout": [],
        }

    def finish(self) -> None:
        """The run's own end: the report, then the wrapper's exit code file."""
        (self.ctx / "result.txt").write_text("done\n")
        time.sleep(0.02)
        (self.ctx / "run.rc").write_text("0\n")

    # -- exercising the step ---------------------------------------------------

    def program(self) -> str:
        from omnimarket.nodes.node_remote_lane_effect.run_retention import (
            retention_script,
        )

        return retention_script(
            str(self.lab), self.receipt, self.ledger, delete=self.delete
        )

    def end(
        self, program: str | None = None
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
        program = program or self.program()
        marker = "\nrequest = json.loads("
        assert program.count(marker) == 1, "the program's request line moved"
        program = program.replace(marker, _PREAMBLE + marker)
        done = subprocess.run(
            ["/bin/sh"],
            input=program,
            env=self.env,
            cwd=self.base,
            capture_output=True,
            text=True,
            timeout=120,
        )
        answer = None
        for line in done.stdout.splitlines():
            if line.startswith("LANE-RETENTION "):
                answer = json.loads(line.partition(" ")[2])
        return done, answer

    def spawn(self, argv: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        env = {**self.env, **kwargs.pop("extra_env", {})}
        kwargs.setdefault("cwd", self.base)
        proc = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL, **kwargs)
        self.processes.append(proc)
        time.sleep(0.2)
        return proc

    def close(self) -> None:
        for proc in self.processes:
            proc.kill()
            proc.wait(timeout=10)
        for directory, names, files in os.walk(self.base):
            for name in names + files:
                path = Path(directory, name)
                if not path.is_symlink():
                    path.chmod(
                        path.stat().st_mode | 0o600 | (0o100 if path.is_dir() else 0)
                    )

    # -- readings the checks make ----------------------------------------------

    def shared_state(self) -> tuple[str, str]:
        return (
            self.g(self.owner, "for-each-ref"),
            "\n".join(
                line
                for line in self.g(
                    self.owner, "worktree", "list", "--porcelain"
                ).splitlines()
                if not line.startswith("prunable")
            ),
        )

    def saved(self, relative: str) -> bytes:
        return (self.archive / "files" / "runs" / RUN / relative).read_bytes()

    def manifest(self) -> dict[str, Any]:
        return dict(json.loads((self.archive / "manifest.json").read_text()))

    def recovered(self, commit: str) -> bool:
        """The commit and its whole tree come back from the home and the archive alone."""
        fresh = self.base / "recover.git"
        shutil.rmtree(fresh, ignore_errors=True)
        self.g(
            self.base,
            "clone",
            "-q",
            "--bare",
            "--no-local",
            str(self.origin),
            str(fresh),
        )
        bundle = self.archive / "commits.bundle"
        try:
            if bundle.is_file():
                self.g(fresh, "bundle", "unbundle", str(bundle))
            self.g(fresh, "rev-list", "--objects", commit)
        except subprocess.CalledProcessError:
            return False
        return True


def install_copy(world: World) -> Path:
    """The host's own installed copy of this package, beside the owner clone.

    A real interpreter of its own, so the program reaches the node's entry the way
    it does on a host: isolated, with nothing from this check's own search path.
    """
    home = world.registry / "omnimarket" / ".venv"
    venv.create(home, symlinks=True, with_pip=False)
    packages = next((home / "lib").glob("python*/site-packages"))
    source = Path(__file__).resolve().parents[3] / "src"
    (packages / "installed.pth").write_text(
        f"{source}\nimport site; site.addsitedir({sysconfig.get_paths()['purelib']!r})\n"
    )
    return home / "bin" / "python"


def good_world(base: Path) -> World:
    world = World(base)
    world.seed()
    world.start()
    world.finish()
    return world
