# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rebuild a project's ``.venv`` beside the live one and swap it in, so no reader sees a half-written package (OMN-19998).

``uv sync`` and ``uv run --frozen`` rewrite ``<project>/.venv`` in place: a package is uninstalled and installed again, and
a process that imports between the two fails with ModuleNotFoundError. Here the live venv is copied to a sibling
directory, uv syncs that copy, its scripts are made to name the live path, and one exchange (renameat2 on Linux,
renamex_np on macOS) makes it live. A reader sees the old venv or the new one, never a partial one. A failed sync removes
the sibling and leaves the live venv as it was.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from omnimarket.handlers.atomic_exchange import exchange_paths

FINGERPRINT_FILE = ".onex-built-for"
BUILD_PREFIX = ".venv.build-"
REBUILT_INPUTS = ("uv.lock", "pyproject.toml")

Runner = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def fingerprint(project: Path, python: str) -> str | None:
    """What the project's environment is built from: the lock, the project file and the interpreter; None with no lock."""
    if not (project / "uv.lock").is_file():
        return None
    digest = hashlib.sha256(python.encode("utf-8"))
    for name in REBUILT_INPUTS:
        path = project / name
        digest.update(name.encode("utf-8"))
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def live_fingerprint(venv: Path) -> str | None:
    try:
        return (venv / FINGERPRINT_FILE).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def point_scripts_at(staging: Path, live: Path) -> None:
    """Scripts uv wrote while the venv sat at the staging path name the live path once swapped in."""
    for folder in (staging / "bin", staging / "Scripts"):
        if not folder.is_dir():
            continue
        for script in folder.iterdir():
            if script.is_symlink() or not script.is_file():
                continue
            try:
                text = script.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if str(staging) in text:
                script.write_text(
                    text.replace(str(staging), str(live)), encoding="utf-8"
                )


def refresh_aside(
    run: Runner, uv: str, python: str, project: Path
) -> subprocess.CompletedProcess[str] | None:
    """Bring ``<project>/.venv`` to the lock without rewriting it in place.

    Returns None when the environment is current or was swapped in, and the failing sync's result when the build failed
    (the live venv untouched). A project with no lock is left alone.
    """
    wanted = fingerprint(project, python)
    live = project / ".venv"
    if wanted is None or live_fingerprint(live) == wanted:
        return None
    # The project directory is the lock: no file for a clone to see as untracked.
    lock = os.open(project, os.O_RDONLY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if live_fingerprint(live) == wanted:  # a peer built it while this call waited
            return None
        staging = project / f"{BUILD_PREFIX}{os.getpid()}"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            if live.is_dir():
                shutil.copytree(live, staging, symlinks=True)
            done = run(
                [
                    "env",
                    f"UV_PROJECT_ENVIRONMENT={staging}",
                    uv,
                    "sync",
                    "--frozen",
                    "--inexact",
                    "--python",
                    python,
                    "--project",
                    str(project),
                ]
            )
            if done.returncode:
                shutil.rmtree(staging, ignore_errors=True)
                return done
            point_scripts_at(staging, live)
            (staging / FINGERPRINT_FILE).write_text(wanted + "\n", encoding="utf-8")
            if live.is_dir():
                exchange_paths(staging, live)
                shutil.rmtree(staging, ignore_errors=True)  # the venv it replaced
            else:
                staging.rename(live)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    finally:
        os.close(lock)
    return None
