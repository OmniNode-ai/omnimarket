# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One environment per lock revision, built once, never changed afterwards; ``.venv`` is only a link to it (OMN-28506).

``<project>/.venvs/<fingerprint>`` is built from the lock into an empty folder, never copied from the live environment,
so damage in the live one is not carried over. It is used only when every install record has METADATA and RECORD and
the programs the units start import from it. It is then made read-only, and ``<project>/.venv`` is exchanged for a
link to it in one step. The environment that was live before is kept, and an older one is removed only when no running
process names it.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import subprocess
import tomllib
from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

from omnimarket.handlers.atomic_exchange import exchange_paths
from omnimarket.handlers.venv_build_aside import FINGERPRINT_FILE, fingerprint

ENVIRONMENTS = ".venvs"
FORMER_RECORD = "former"
"""The file in ``.venvs`` that names the environment which was live before the present one."""
FOLDER_PREFIX = "former-folder-"
"""The name given to a real ``.venv`` folder that a link replaced."""
_IMPORT_SCRIPT = (
    "import importlib, json, sys\n"
    "bad = []\n"
    "for name in sys.argv[1:]:\n"
    "    try:\n"
    "        importlib.import_module(name)\n"
    "    except BaseException as error:\n"
    "        bad.append(f'{name}: {type(error).__name__}: {error}')\n"
    "sys.stderr.write(json.dumps(bad) if bad else '')\n"
    "sys.exit(1 if bad else 0)\n"
)

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]
ProcessTexts = Callable[[], Iterable[bytes]]


@dataclass(frozen=True)
class LockEnvironment:
    """The environment of the present lock, or the cause it is not used."""

    path: Path | None
    cause: str = ""
    removed: tuple[Path, ...] = ()


def environment_fingerprint(project: Path, python: str) -> str | None:
    """The fingerprint of lock, project file and interpreter; None for a project with no lock."""
    interpreter = os.path.realpath(python) if os.path.isabs(python) else python
    return fingerprint(project, interpreter)


def declared_extras(project: Path, wanted: Sequence[str]) -> list[str]:
    """The wanted extras that the project file declares."""
    try:
        document = tomllib.loads(
            (project / "pyproject.toml").read_text(encoding="utf-8")
        )
    except (OSError, tomllib.TOMLDecodeError):
        return []
    declared = document.get("project", {}).get("optional-dependencies", {})
    return [name for name in wanted if name in declared]


def install_record_damage(environment: Path) -> str:
    """The install records that lack METADATA or RECORD, named; empty when every record is whole."""
    bad = [
        f"{record.name} lacks {name}"
        for record in sorted(environment.glob("lib/python*/site-packages/*.dist-info"))
        for name in ("METADATA", "RECORD")
        if not (record / name).is_file()
    ]
    return "; ".join(bad)


def unimportable(run: Runner, environment: Path, programs: Sequence[str]) -> str:
    """The programs that do not import from the environment, named; empty when all do."""
    if not programs:
        return ""
    done = run(
        [str(environment / "bin" / "python"), "-P", "-c", _IMPORT_SCRIPT, *programs]
    )
    if done.returncode == 0:
        return ""
    try:
        return "; ".join(json.loads(done.stderr.strip().splitlines()[-1]))
    except (ValueError, IndexError):
        return f"the import check ended with {done.returncode}: {done.stderr.strip()}"


def _damage(run: Runner, environment: Path, programs: Sequence[str]) -> str:
    records = install_record_damage(environment)
    if records:
        return f"damaged install record: {records}"
    imports = unimportable(run, environment, programs)
    return f"cannot import: {imports}" if imports else ""


def _modes(root: Path, change: Callable[[int], int]) -> None:
    """Apply ``change`` to the mode of the tree, its folders and files; links are not followed."""
    for parent, folders, files in os.walk(root):
        for name in (*folders, *files):
            path = Path(parent) / name
            if not path.is_symlink():
                path.chmod(change(stat.S_IMODE(path.lstat().st_mode)))
    root.chmod(change(stat.S_IMODE(root.stat().st_mode)))


def make_read_only(environment: Path) -> None:
    _modes(environment, lambda mode: mode & ~0o222)


def _sealed(environment: Path) -> bool:
    """Built, checked and read-only. The root is made read-only last, so a build stopped before that is built again."""
    return (environment / FINGERPRINT_FILE).is_file() and not (
        environment.stat().st_mode & 0o222
    )


def remove_tree(root: Path) -> None:
    """``shutil.rmtree`` for a tree that holds read-only environments."""
    for parent, folders, _ in os.walk(root):
        for name in folders:
            path = Path(parent) / name
            if not path.is_symlink():
                mode = stat.S_IMODE(path.lstat().st_mode)
                if not mode & stat.S_IWUSR:
                    path.chmod(mode | stat.S_IWUSR)
    if root.is_dir() and not root.is_symlink():
        root.chmod(stat.S_IMODE(root.stat().st_mode) | stat.S_IWUSR)
    shutil.rmtree(root)


def _environments(project: Path) -> Path:
    """``<project>/.venvs``, which ignores itself so a checkout stays clean."""
    folder = project / ENVIRONMENTS
    folder.mkdir(exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.is_file():
        ignore.write_text("*\n", encoding="utf-8")
    return folder


def _ignore_link(run: Runner, project: Path) -> None:
    """A ``.venv/`` ignore line does not match a link, so the checkout's own exclude file names it."""
    if not (project / ".git").is_dir():
        return
    if run(["git", "-C", str(project), "check-ignore", "-q", ".venv"]).returncode == 0:
        return
    exclude = project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    with exclude.open("a", encoding="utf-8") as stream:
        stream.write("\n/.venv\n")


def switch(project: Path, environment: Path) -> Path | None:
    """Make ``.venv`` a link to the environment in one exchange; returns what was live before, now kept."""
    live = project / ".venv"
    folder = _environments(project)
    pending = project / f".venv.next-{os.getpid()}"
    pending.unlink(missing_ok=True)
    pending.symlink_to(environment.relative_to(project))
    former: Path | None = None
    try:
        if live.is_symlink():
            former = project / live.readlink()
            if former == environment:
                return None
            pending.replace(live)
        elif live.is_dir():
            exchange_paths(pending, live)
            former = folder / f"{FOLDER_PREFIX}{os.getpid()}"
            pending.rename(former)
        else:
            pending.replace(live)
    finally:
        if pending.is_symlink():
            pending.unlink()
    if former is not None:
        (folder / FORMER_RECORD).write_text(former.name + "\n", encoding="utf-8")
    return former


def _remove_unused(project: Path, processes: ProcessTexts) -> tuple[Path, ...]:
    """Remove the environments older than the former one that no process names; none when that cannot be read."""
    folder = project / ENVIRONMENTS
    live = project / ".venv"
    if not live.is_symlink():
        return ()
    keep = {(project / live.readlink()).name}
    with suppress(FileNotFoundError):
        keep.add((folder / FORMER_RECORD).read_text(encoding="utf-8").strip())
    unused = {
        entry: os.fsencode(f"{ENVIRONMENTS}/{entry.name}")
        for entry in folder.iterdir()
        if entry.is_dir() and not entry.is_symlink() and entry.name not in keep
    }
    if not unused:
        return ()
    try:
        for text in processes():
            unused = {entry: name for entry, name in unused.items() if name not in text}
    except (OSError, ValueError):
        return ()
    removed = []
    for entry in sorted(unused):
        with suppress(OSError):
            remove_tree(entry)
            removed.append(entry)
    return tuple(removed)


def ensure_environment(
    run: Runner,
    uv: str,
    python: str,
    project: Path,
    *,
    programs: Sequence[str],
    processes: ProcessTexts,
    extras: Sequence[str] = (),
) -> LockEnvironment:
    """Build the environment of the present lock if it is missing, check it, and make ``.venv`` link to it.

    On any cause the live ``.venv`` is left as it was. A project with no lock is left alone (``path`` None, no cause).
    """
    wanted = environment_fingerprint(project, python)
    if wanted is None:
        return LockEnvironment(None)
    # The project directory is the lock: no file for a clone to see as untracked.
    lock = os.open(project, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        target = _environments(project) / wanted
        finished = _sealed(target)
        if not finished:
            if target.exists():
                remove_tree(target)  # a build that was stopped; it was never linked
            cause = _build(run, uv, python, project, target, extras)
        else:
            cause = ""
        cause = cause or _damage(run, target, programs)
        if cause:
            # Only what this call built is removed. A finished one may be the former environment, or hold a running
            # process, and its check can fail for a cause in the sources it imports.
            if not finished and target.exists():
                remove_tree(target)
            return LockEnvironment(None, cause)
        if not finished:
            (target / FINGERPRINT_FILE).write_text(wanted + "\n", encoding="utf-8")
            make_read_only(target)
        _ignore_link(run, project)
        switch(project, target)
        return LockEnvironment(target, removed=_remove_unused(project, processes))
    finally:
        os.close(lock)


def _build(
    run: Runner,
    uv: str,
    python: str,
    project: Path,
    target: Path,
    extras: Sequence[str],
) -> str:
    """``uv sync`` into the empty folder; the cause when it fails."""
    done = run(
        [
            "env",
            f"UV_PROJECT_ENVIRONMENT={target}",
            uv,
            "sync",
            "--frozen",
            "--compile-bytecode",
            *[
                word
                for name in declared_extras(project, extras)
                for word in ("--extra", name)
            ],
            "--python",
            python,
            "--project",
            str(project),
        ]
    )
    if done.returncode:
        return f"the build ended with {done.returncode}: {(done.stderr or done.stdout).strip()}"
    if not (target / "bin").is_dir():
        return "the build wrote no environment"
    return ""


__all__ = [
    "ENVIRONMENTS",
    "LockEnvironment",
    "ensure_environment",
    "environment_fingerprint",
    "install_record_damage",
    "make_read_only",
    "remove_tree",
    "switch",
]
