# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Install the pinned build and run it on a copy of one commit, with no network.

The tool is one file taken out of the published wheel. Nothing of the wheel is
executed to install it, its ``install``, ``mcp``, ``serve`` and ``upgrade`` commands
are never called, and it is given an empty home of its own, so it cannot write a hook
or a config into a user's. It runs in a network namespace with no interface but
loopback; there is no setting that gives it one.
"""

from __future__ import annotations

import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
import zipfile
from collections.abc import Callable, Collection, Iterator, Sequence
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaRelease,
    ModelEnolaRepo,
    ModelEnolaSettings,
)

_TEXT_SUFFIXES = frozenset({".py", ".yaml", ".yml", ".toml", ".sh", ".json", ".cfg"})
_SYSTEM_LINKS = (
    ("usr/bin", "/bin"),
    ("usr/lib", "/lib"),
    ("usr/lib64", "/lib64"),
)

# argv, timeout seconds -> exit code, last output
Execute = Callable[[Sequence[str], int], tuple[int, str]]
# url, timeout seconds -> the file
Fetch = Callable[[str, int], bytes]


class EnolaRefusedError(RuntimeError):
    """The node will not run: a pin does not match or an input is not allowed."""


class EnolaFailedError(RuntimeError):
    """The tool ran and gave no usable graph."""


def _digest(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def binary_path(settings: ModelEnolaSettings) -> Path:
    return Path(settings.tool_dir) / f"enola-{settings.release.version}"


def verified_binary(settings: ModelEnolaSettings) -> Path:
    """The installed binary, or a refusal when it is not the pinned one."""
    path = binary_path(settings)
    if not path.is_file():
        raise EnolaRefusedError(f"{path} is not installed; run the install command")
    actual = _digest(path)
    if actual != settings.release.binary_sha256:
        raise EnolaRefusedError(
            f"{path} hashes to {actual}, the pin is {settings.release.binary_sha256}"
        )
    return path


def _extract_binary(release: ModelEnolaRelease, wheel: bytes) -> bytes:
    """The binary inside a wheel whose digest matched, when its digest matches too."""
    with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
        binary = archive.read(release.wheel_member)
    actual = hashlib.sha256(binary).hexdigest()
    if actual != release.binary_sha256:
        raise EnolaRefusedError(
            f"the binary hashes to {actual}, the pin is {release.binary_sha256}"
        )
    return binary


def _binary_from_source(release: ModelEnolaRelease, source: Path) -> bytes:
    """The pinned binary out of a host file that is the binary or the wheel."""
    if not source.is_file():
        raise EnolaRefusedError(f"{source} is not a regular file")
    try:
        data = source.read_bytes()
    except OSError as exc:
        raise EnolaRefusedError(f"{source} cannot be read: {exc}") from exc
    actual = hashlib.sha256(data).hexdigest()
    if actual == release.binary_sha256:
        return data
    if actual == release.wheel_sha256:
        return _extract_binary(release, data)
    raise EnolaRefusedError(
        f"{source} hashes to {actual}, the binary pin is {release.binary_sha256} "
        f"and the wheel pin is {release.wheel_sha256}"
    )


def install_binary(
    settings: ModelEnolaSettings, fetch: Fetch, source: Path | None = None
) -> Path:
    """Put the pinned binary in place, from ``source`` with no fetch, else the wheel."""
    release = settings.release
    if source is not None:
        binary = _binary_from_source(release, source)
    else:
        wheel = fetch(settings.wheel_url, settings.limits.timeout_seconds)
        actual = hashlib.sha256(wheel).hexdigest()
        if actual != release.wheel_sha256:
            raise EnolaRefusedError(
                f"the wheel hashes to {actual}, the published value is {release.wheel_sha256}"
            )
        binary = _extract_binary(release, wheel)
    path = binary_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, staged_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    staged = Path(staged_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(binary)
        staged.chmod(0o555)
        staged.replace(path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
    return path


def resolve_commit(repo: ModelEnolaRepo, ref: str, timeout: int) -> str:
    """The full commit id a ref of the clone names."""
    done = subprocess.run(
        ["git", "-C", repo.clone, "rev-parse", "--verify", "--end-of-options",
         f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout,
        env=scrub_git_location_env(),
    )  # fmt: skip
    if done.returncode != 0:
        raise EnolaRefusedError(f"{repo.name} has no commit {ref}")
    return done.stdout.strip()


def copy_commit(repo: ModelEnolaRepo, sha: str, target: Path, timeout: int) -> None:
    """The committed files at ``sha``. The clone and its working tree are not touched."""
    done = subprocess.run(
        ["git", "-C", repo.clone, "archive", "--format=tar", sha],
        capture_output=True,
        check=False,
        timeout=timeout,
        env=scrub_git_location_env(),
    )
    if done.returncode != 0:
        said = done.stderr.decode(errors="replace").strip()[-300:]
        raise EnolaRefusedError(f"{repo.name}@{sha} cannot be read: {said}")
    target.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        archive.extractall(target, filter="data")
    for omitted in repo.omit_paths:
        (target / omitted).unlink(missing_ok=True)


def sandbox_argv(
    settings: ModelEnolaSettings, binary: Path, tree: Path, home: Path
) -> list[str]:
    """The whole command: limits outside, then no network, then the tool."""
    limits = settings.limits
    argv = [
        "systemd-run", "--user", "--scope", "--quiet", "--collect",
        "-p", f"MemoryMax={limits.memory_mb}M",
        "-p", "MemorySwapMax=0",
        "-p", f"CPUQuota={limits.cpu_percent}%",
        "nice", "-n", "10",
        "bwrap", "--die-with-parent", "--new-session",
        "--unshare-net", "--unshare-pid", "--unshare-ipc", "--clearenv",
        "--ro-bind", "/usr", "/usr",
    ]  # fmt: skip
    for source, link in _SYSTEM_LINKS:
        argv += ["--symlink", source, link]
    return [
        *argv,
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--bind", str(home), "/sandbox",
        "--bind", str(tree), f"/read/{tree.name}",
        "--ro-bind", str(binary), "/opt/enola",
        "--setenv", "HOME", "/sandbox",
        "--setenv", "PATH", "/usr/bin",
        "--setenv", "ENOLA_NO_UPDATE_CHECK", "1",
        "--setenv", "ENOLA_NO_PROMPTS", "1",
        "--chdir", "/read",
        "/opt/enola", "--generate", f"/read/{tree.name}",
    ]  # fmt: skip


def execute(argv: Sequence[str], timeout: int) -> tuple[int, str]:
    """Run the command; a run past its time is stopped with everything it started."""
    try:
        done = subprocess.run(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise EnolaFailedError(f"stopped after {timeout} seconds") from exc
    except FileNotFoundError as exc:
        raise EnolaRefusedError(f"this host has no {exc.filename}") from exc
    return done.returncode, done.stdout.decode(errors="replace")[-600:]


def generate(
    settings: ModelEnolaSettings, tree: Path, home: Path, run: Execute = execute
) -> Path:
    """Index ``tree`` and return the directory that holds the facts."""
    home.mkdir(parents=True, exist_ok=True)
    code, said = run(
        sandbox_argv(settings, verified_binary(settings), tree, home),
        settings.limits.timeout_seconds,
    )
    output = tree / settings.release.output_dir
    if code != 0 or not (output / "facts.jsonl").is_file():
        raise EnolaFailedError(f"exit {code}: {said.strip()}")
    return output


def text_files(tree: Path, output_dir: str) -> Iterator[tuple[str, str]]:
    """Code and settings files of the copy, never the tool's own output."""
    for root, names, files in os.walk(tree):
        names[:] = [n for n in names if n not in {output_dir, "node_modules"}]
        for name in files:
            path = Path(root, name)
            if path.suffix in _TEXT_SUFFIXES and not path.is_symlink():
                yield (
                    path.relative_to(tree).as_posix(),
                    path.read_text(encoding="utf-8", errors="replace"),
                )


def lines_in_clone(
    repo: ModelEnolaRepo, names: Collection[str], timeout: int
) -> Iterator[tuple[str, int, str]]:
    """Lines of the repository's default branch that hold one of ``names``."""
    if not names:
        return
    done = subprocess.run(
        ["git", "-C", repo.clone, "grep", "--no-color", "-nIwFz", "-f", "-", repo.ref,
         "--", *(f"*{suffix}" for suffix in sorted(_TEXT_SUFFIXES))],
        input="\n".join(sorted(names)).encode(),
        capture_output=True,
        check=False,
        timeout=timeout,
        env=scrub_git_location_env(),
    )  # fmt: skip
    if done.returncode not in {0, 1}:
        said = done.stderr.decode(errors="replace").strip()[-300:]
        raise EnolaRefusedError(f"{repo.name}@{repo.ref} cannot be searched: {said}")
    for row in done.stdout.decode(errors="replace").splitlines():
        place, number, text = [*row.split("\0", 2), "", ""][:3]
        if number.isdigit():
            yield f"{repo.name}:{place.partition(':')[2]}", int(number), text.strip()


def read_text(tree: Path, path: str) -> str | None:
    try:
        return (tree / path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
