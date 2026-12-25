# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read every code copy and name the stale ones, without fetching or writing.

A clone that stops updating says nothing by itself. This reads the refs the clone sync last
wrote: how many commits of the copy's origin branch it has not taken and how old the oldest of
them is, and any ref lock no process holds. It never fetches, so it cannot see a commit that no
fetch has brought to the host.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_stale_code_copy_effect.models.model_stale_code_copy import (
    ModelCodeCopy,
    ModelCopyLimits,
)


def git_read(copy: Path, timeout_s: float, *args: str) -> tuple[int, str, str]:
    """One git read with optional locks and lazy fetches off: (exit, stdout, stderr)."""
    # A built environment: an inherited GIT_DIR would point every read at one repository.
    env = {"PATH": os.defpath, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1"}
    try:
        done = subprocess.run(
            ["git", "-C", str(copy), *args],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {args[0]} did not answer in {timeout_s:g}s"
    return done.returncode, done.stdout.strip(), " ".join(done.stderr.split())[:160]


def _clones_under(directory: Path) -> list[Path]:
    """Direct children holding a ``.git`` directory; a linked worktree holds a file."""
    return sorted(
        child
        for child in directory.iterdir()
        if not child.is_symlink() and (child / ".git").is_dir()
    )


def discover_copies(registry_root: Path, extra_roots: Sequence[Path]) -> list[Path]:
    """The registry root, the clones in it, and each extra root with the clones in it."""
    found: list[Path] = []
    for root in (registry_root, *extra_roots):
        if (root / ".git").is_dir():
            found.append(root)
        found.extend(_clones_under(root))
    return list(dict.fromkeys(found))


def clones_beside(registry_root: Path) -> list[Path]:
    """The clones next to the registry root and the clones in them: protected from an unpack."""
    found: list[Path] = []
    for sibling in _clones_under(registry_root.parent):
        if sibling != registry_root:
            found.append(sibling)
            found.extend(_clones_under(sibling))
    return found


def format_age(seconds: float) -> str:
    total = max(int(seconds), 0)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h{minutes:02d}m"
    return f"{minutes}m{secs:02d}s"


def _origin_branch(copy: Path, timeout_s: float) -> str | None:
    """The checked-out branch's origin ref, else the branch origin/HEAD names."""
    code, current, _ = git_read(
        copy, timeout_s, "symbolic-ref", "--quiet", "--short", "HEAD"
    )
    if code == 0:
        ref = f"refs/remotes/origin/{current}"
        if git_read(copy, timeout_s, "rev-parse", "--verify", "--quiet", ref)[0] == 0:
            return f"origin/{current}"
    code, default, _ = git_read(
        copy,
        timeout_s,
        "symbolic-ref",
        "--quiet",
        "--short",
        "refs/remotes/origin/HEAD",
    )
    return default if code == 0 else None


def read_copy(copy: Path, now: float, timeout_s: float) -> ModelCodeCopy:
    branch = _origin_branch(copy, timeout_s)
    if branch is None:
        return ModelCodeCopy(
            path=str(copy), error="no origin branch ref to compare with"
        )
    code, out, err = git_read(
        copy, timeout_s, "log", "--format=%ct", f"HEAD..{branch}", "--"
    )
    if code != 0:
        return ModelCodeCopy(
            path=str(copy), branch=branch, error=err or f"git log exit {code}"
        )
    times = [int(line) for line in out.splitlines()]
    return ModelCodeCopy(
        path=str(copy),
        branch=branch,
        behind=len(times),
        oldest_age_s=now - min(times) if times else None,
    )


def _holders(lock: Path, timeout_s: float) -> tuple[bool, str]:
    """(some process holds the lock, why that could not be read)."""
    try:
        done = subprocess.run(
            ["lsof", "-F", "p", "--", str(lock)],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, type(exc).__name__
    if done.stdout.strip():
        return True, ""
    # lsof exits 1 with nothing to say when no process holds the file.
    if done.returncode in (0, 1) and not done.stderr.strip():
        return False, ""
    return False, f"lsof exit {done.returncode}"


def _ref_lock_lines(copy: Path, now: float, limits: ModelCopyLimits) -> list[str]:
    git_dir = copy / ".git"
    refs = git_dir / "refs"
    # A ref sits at least one directory below refs/, except refs/stash. Any other file directly
    # there is not git's: the clone sync keeps its own flock file there.
    locks = [git_dir / "HEAD.lock", git_dir / "packed-refs.lock", refs / "stash.lock"]
    locks.extend(sorted(p for p in refs.rglob("*.lock") if p.parent != refs))
    lines: list[str] = []
    for lock in locks:
        try:
            age = now - lock.stat().st_mtime
        except FileNotFoundError:
            continue
        if age < limits.lock_settle_seconds:
            continue
        held, error = _holders(lock, limits.git_timeout_seconds)
        where = f"path={copy} lock={lock} age={format_age(age)}"
        if error:
            lines.append(f"- code-copy ref-lock {where} holder=unreadable ({error})")
        elif not held:
            lines.append(f"- code-copy ownerless-ref-lock {where}")
    return lines


def read_code_copies(
    registry_root: Path,
    extra_roots: Sequence[Path],
    *,
    now: float,
    limits: ModelCopyLimits,
) -> tuple[list[ModelCodeCopy], list[str]]:
    """Every copy read, and one line per stale or unreadable copy and per ref lock."""
    copies: list[ModelCodeCopy] = []
    lines: list[str] = []
    for path in discover_copies(registry_root, extra_roots):
        copy = read_copy(path, now, limits.git_timeout_seconds)
        copies.append(copy)
        if copy.behind is None:
            lines.append(f"- code-copy unreadable path={path} error={copy.error}")
        elif (
            copy.oldest_age_s is not None
            and copy.oldest_age_s > limits.stale_after_seconds
        ):
            lines.append(
                f"- code-copy stale path={path} branch={copy.branch} "
                f"behind={copy.behind} oldest_age={format_age(copy.oldest_age_s)}"
            )
        lines.extend(_ref_lock_lines(path, now, limits))
    return copies, lines
