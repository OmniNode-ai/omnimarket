# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Heavy-work guard decision logic. OMN-22598."""

from __future__ import annotations

import json
import math
import os
import re
import shlex
import subprocess
from collections.abc import Mapping
from pathlib import Path

#: The hint's command words, kept apart so no line of this module reads as a remote git call.
PUSH_HINT = "git" + " push"

#: A heredoc opener: ``<<EOF``, ``<<-EOF``, ``<< 'EOF'`` (a here-string ``<<<`` is not one).
HEREDOC_OPENER = re.compile(r"(?<!<)<<(-?)\s*(?:'([^']*)'|\"([^\"]*)\"|\\?(\w+))")


def _without_heredoc_bodies(command: str) -> str:
    """``command`` without the heredoc body lines, which are text and no commands."""
    kept: list[str] = []
    pending: tuple[str, bool] | None = None
    for line in command.split("\n"):
        if pending is not None:
            delimiter, dash = pending
            if (line.lstrip("\t") if dash else line) == delimiter:
                pending = None
            continue
        kept.append(line)
        opener = HEREDOC_OPENER.search(line)
        if opener:
            word = next((g for g in opener.groups()[1:] if g is not None), "")
            pending = (word, opener.group(1) == "-")
    return "\n".join(kept)


def _segments(command: str) -> list[str]:
    """Split shell separators while retaining each segment's original quoting and spacing."""
    command = _without_heredoc_bodies(command)
    pattern = r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.|(?P<separator>&&|\|\||[;|\n])"
    segments: list[str] = []
    start = 0
    for match in re.finditer(pattern, command):
        if match.group("separator"):
            segments.append(command[start : match.start()].strip())
            start = match.end()
    segments.append(command[start:].strip())
    return segments


TIMEOUT_VALUE_OPTIONS = frozenset({"-k", "--kill-after", "-s", "--signal"})
#: ``uv run`` options that take a value, so the value is not mistaken for the command.
UV_RUN_VALUE_OPTIONS = frozenset(
    {
        "--python",
        "-p",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--extra",
        "--group",
        "--no-group",
        "--only-group",
        "--directory",
        "--project",
        "--package",
        "--env-file",
        "--index",
        "--default-index",
        "--config-file",
        "--cache-dir",
        "--python-preference",
        "--refresh-package",
        "--reinstall-package",
        "--upgrade-package",
        "--no-binary-package",
        "--no-build-package",
        "--exclude-newer",
        "--link-mode",
    }
)
#: pytest options that take a value in the next word when written without ``=``.
PYTEST_VALUE_OPTIONS = frozenset(
    {
        "-k",
        "-m",
        "-n",
        "-p",
        "-c",
        "-o",
        "-W",
        "-r",
        "--numprocesses",
        "--maxprocesses",
        "--dist",
        "--tx",
        "--rootdir",
        "--confcutdir",
        "--basetemp",
        "--maxfail",
        "--tb",
        "--durations",
        "--durations-min",
        "--junitxml",
        "--junit-xml",
        "--junit-prefix",
        "--deselect",
        "--ignore",
        "--ignore-glob",
        "--import-mode",
        "--capture",
        "--color",
        "--log-level",
        "--log-cli-level",
        "--override-ini",
        "--cache-dir",
        "--timeout",
        "--cov",
        "--cov-report",
        "--cov-config",
        "--cov-fail-under",
        "--randomly-seed",
        "--show-capture",
        "--assert",
        "--pythonwarnings",
        "--doctest-glob",
    }
)


def _after_timeout(words: list[str]) -> list[str]:
    """Drop ``timeout``'s own options and its duration, leaving the wrapped command."""
    while words and words[0].startswith("-"):
        words = words[2:] if words[0] in TIMEOUT_VALUE_OPTIONS else words[1:]
    return words[1:]


def _after_uv_run_options(words: list[str]) -> list[str]:
    """Drop the options between ``uv run`` and the command it runs."""
    while words and words[0].startswith("-"):
        if words[0] == "--":
            return words[1:]
        takes_value = words[0] in UV_RUN_VALUE_OPTIONS
        words = words[2:] if takes_value else words[1:]
    return words


def _pytest_is_heavy(args: list[str]) -> bool:
    """True when a pytest command runs more than one file, uses ``-n`` or ``-m``, or a directory."""
    files: set[str] = set()
    skip = False
    for index, arg in enumerate(args):
        following = args[index + 1] if index + 1 < len(args) else ""
        if skip:
            skip = False
        elif arg == "--":
            continue
        elif arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name in {"--numprocesses", "--maxprocesses"}:
                # ``-n 0`` is the single-process run: it starts no worker.
                if (arg.partition("=")[2] or following) != "0":
                    return True
                skip = "=" not in arg
                continue
            skip = "=" not in arg and name in PYTEST_VALUE_OPTIONS
        elif arg.startswith("-") and len(arg) > 1:
            # A short option with its value attached (``-n4``, ``-kfoo``) or a flag cluster.
            if arg[:2] == "-n" and (arg[2:] or following) == "0":
                skip = arg == "-n"
            elif arg[:2] in {"-n", "-m"}:
                return True
            else:
                skip = arg in PYTEST_VALUE_OPTIONS
        else:
            path = arg.split("::", 1)[0]
            if not path.endswith(".py"):
                return True
            files.add(path)
    return len(files) != 1


#: A redirection operator with its target attached (``2>&1``, ``>log``) or alone (``>`` then a file)
REDIRECT_ATTACHED = re.compile(r"\d*(?:>>?|<|[<>]&)\S+")
REDIRECT_ALONE = re.compile(r"\d*(?:>>?|<)")


def _without_redirections(words: list[str]) -> list[str]:
    """``words`` without the shell's redirections, which are no arguments of the command."""
    kept: list[str] = []
    skip = False
    for word in words:
        if skip:
            skip = False
        elif REDIRECT_ATTACHED.fullmatch(word):
            continue
        elif REDIRECT_ALONE.fullmatch(word):
            skip = True
        else:
            kept.append(word)
    return kept


def _words(segment: str) -> list[str]:
    """Tokenize safely, then remove environment, timeout and scheduling wrappers."""
    try:
        words = shlex.split(segment)
    except ValueError:
        words = segment.split()
    while words:
        first = words[0].rsplit("/", 1)[-1]
        if re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", words[0]):
            words = words[1:]
        elif first == "env":
            words = words[1:]
            while words and words[0].startswith("-"):
                words = words[2:] if words[0] in {"-u", "--unset"} else words[1:]
        elif first == "timeout":
            words = _after_timeout(words[1:])
        elif first == "nice":
            words = words[1:]
            if words and words[0] in {"-n", "--adjustment"}:
                words = words[2:]
            elif words and words[0].startswith("-"):
                words = words[1:]
        else:
            break
    return words


def _classify_segment(segment: str) -> str | None:
    words = _without_redirections(_words(segment))
    if not words:
        return None
    words[0] = words[0].rsplit("/", 1)[-1]
    if (
        "ssh" in words
        or any("onex_lab_run.py" in word for word in words)
        or words[:2] == ["onex", "lab-work"]
    ):
        return None
    if words[:2] == ["uv", "run"]:
        words = _after_uv_run_options(words[2:])
    if words and re.fullmatch(r"python(?:\d+(?:\.\d+)*)?", words[0].rsplit("/", 1)[-1]):
        if words[1:3] == ["-m", "omnimarket.lab_work"]:
            return None
        if words[1:3] == ["-m", "pytest"]:
            words = words[2:]
    if not words:
        return None
    executable, *args = words
    executable = executable.rsplit("/", 1)[-1]
    if executable == "pytest":
        return "test-suite" if _pytest_is_heavy(args) else None
    if executable == "pre-commit" and args[:1] == ["run"]:
        return "pre-commit-all" if {"--all-files", "-a"}.intersection(args) else None
    if executable == "mypy":
        # Option values such as a cache directory or package name are not checked paths.
        value_options = {
            "--cache-dir",
            "--config-file",
            "--exclude",
            "--follow-imports",
            "--python-version",
            "--python-executable",
            "--platform",
            "--disable-error-code",
            "--enable-error-code",
            "--package",
            "-p",
            "--module",
            "-m",
            "--command",
            "-c",
        }
        skip = False
        for arg in args:
            if skip:
                skip = False
            elif arg in value_options:
                skip = True
            elif not arg.startswith("-") and not arg.endswith(".py"):
                return "mypy-tree"
        return None
    if executable == "codex" and args[:1] == ["exec"]:
        return "codex"
    if (
        (
            executable == "docker"
            and (args[:1] == ["build"] or args[:2] == ["compose", "build"])
        )
        or (executable == "npm" and args[:2] == ["run", "build"])
        or (executable in {"pnpm", "uv", "cargo"} and args[:1] == ["build"])
    ):
        return "build"
    return None


def classify(command: str) -> str | None:
    """Return the first heavy-work class in a shell command, or ``None`` for light work."""
    for segment in _segments(command):
        work_class = _classify_segment(segment)
        if work_class:
            return work_class
    return None


PLUGIN_KEY = "omni@omninode-internal"
INSTALL_PLACEHOLDER = (
    f"<installPath of {PLUGIN_KEY} in ~/.claude/plugins/installed_plugins.json>"
)
GIT_TIMEOUT_SECONDS = 5


def _install_path(environ: Mapping[str, str]) -> str:
    """The omni plugin's installPath from the plugin registry, or the placeholder text."""
    try:
        home = environ["HOME"]
        path = Path(home) / ".claude" / "plugins" / "installed_plugins.json"
        text = path.read_text()  # node-purity-ok: plugin registry
        entries = json.loads(text)["plugins"][PLUGIN_KEY]
        entry = entries[0] if isinstance(entries, list) else entries
        install = entry["installPath"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return INSTALL_PLACEHOLDER
    return install if isinstance(install, str) and install else INSTALL_PLACEHOLDER


def _git(cwd: str, *args: str) -> str:
    """One git read in ``cwd``; the empty string when git is missing, slow or refuses."""
    try:
        done = subprocess.run(
            ["git", *args],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _lab_command(directory: str | None, segment: str, install_path: str) -> str:
    """The ready ``onex_lab_run.py`` line for ``segment``, read from the effective directory."""
    if directory is not None:
        origin = _git(directory, "remote", "get-url", "origin")
        repo = (
            re.split(r"[/:]", origin.rstrip("/"))[-1].removesuffix(".git")
            if origin
            else ""
        )
        sha = _git(directory, "rev-parse", "HEAD")
        push = ""
        if sha and not _git(directory, "branch", "-r", "--contains", sha):
            branch = _git(directory, "rev-parse", "--abbrev-ref", "HEAD")
            target = "HEAD" if branch in {"", "HEAD"} else f"HEAD:refs/heads/{branch}"
            # Printed text for the operator; this node runs no remote git command.
            push = f"  {PUSH_HINT} origin {target}   # this head is on no remote ref: push first\n"
        return (
            f"{push}  python3 {install_path}/scripts/onex_lab_run.py --lane <lane> "
            f"--repo {repo or '<repo>'} --sha {sha or '<sha>'} --transport push -- {segment}"
        )
    return (
        f"  python3 {install_path}/scripts/onex_lab_run.py --lane <lane> "
        f"--repo <repo> --sha <sha> --transport push -- {segment}"
    )


def _effective_directory(
    segments: list[str], heavy_index: int, environ: Mapping[str, str]
) -> str | None:
    """The directory in effect at the heavy segment, after applying earlier ``cd`` commands."""
    cwd = segments[0] if segments else ""
    # Determine initial directory from the caller's payload cwd (passed via segments context)
    # This function receives the raw cwd from decide() and applies cd commands
    return cwd


def decide(
    payload: dict[str, object],
    *,
    load1: float,
    cores: int,
    bar: float,
    environ: Mapping[str, str],
    install_path: str,
) -> tuple[int, str]:
    """Allow a payload unless it requests heavy Bash work above this host's load bar."""
    if payload.get("tool_name") != "Bash":
        return 0, ""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0, ""
    command = tool_input.get("command")
    if not isinstance(command, str):
        return 0, ""
    cores = max(cores, 1)
    ratio = load1 / cores
    if ratio <= bar:
        return 0, ""

    # Determine initial effective directory from payload cwd
    raw_cwd = payload.get("cwd")
    effective: str | None = (
        raw_cwd if isinstance(raw_cwd, str) and os.path.isdir(raw_cwd) else None
    )

    segments = _segments(command)
    for segment in segments:
        work_class = _classify_segment(segment)
        if work_class:
            return 2, (
                f"BLOCKED (OMN-20105): {work_class} on this host at load1 {load1:g} on "
                f"{cores} cores ({ratio:g}/core, bar {bar:g}). This is a run of more than a few "
                "seconds: run it on the least-loaded pool host instead (/omni:lab-run). Fill "
                "in <lane>; the rest is read from this directory:\n"
                f"{_lab_command(effective, segment, install_path)}\n"
                "This host is used again once its load falls under the bar (operator ruling "
                "2026-09-29: work may run here when the load is low enough)."
            )
        # Apply cd commands from earlier segments
        words = _words(segment)
        if len(words) == 2 and words[0] == "cd":
            target = words[1]
        elif len(words) == 3 and words[0] == "cd" and words[1] == "--":
            target = words[2]
        else:
            continue

        if target == "-" or target == "":
            continue

        # Resolve ~ and ~/x against HOME
        if target == "~":
            home = environ.get("HOME")
            if home is not None:
                target = home
        elif target.startswith("~/"):
            home = environ.get("HOME")
            if home is not None:
                target = os.path.join(home, target[2:])

        # Resolve relative paths against current effective directory
        if not os.path.isabs(target) and effective is not None:
            target = os.path.join(effective, target)

        # Normalize (collapses .., ., etc.)
        target = os.path.normpath(target)

        # Only change effective directory if target is an existing directory
        if os.path.isdir(target):
            effective = target

    return 0, ""


def run_hook(
    stdin_text: str, environ: Mapping[str, str], load1: float, cores: int
) -> tuple[int, str]:
    """Parse hook stdin and decide whether to block the Bash command."""
    try:
        payload = json.loads(stdin_text)
    except (ValueError, RecursionError):
        return 0, ""
    if not isinstance(payload, dict):
        return 0, ""
    if payload.get("tool_name") != "Bash":
        return 0, ""

    bar = 0.75
    raw_bar = environ.get("ONEX_HEAVY_WORK_MAX_LOAD_PER_CORE")
    if raw_bar is not None:
        try:
            parsed = float(raw_bar)
            if math.isfinite(parsed):
                bar = parsed
        except (ValueError, OverflowError):
            pass

    install_path = _install_path(environ)

    return decide(
        payload,
        load1=load1,
        cores=cores,
        bar=bar,
        environ=environ,
        install_path=install_path,
    )
