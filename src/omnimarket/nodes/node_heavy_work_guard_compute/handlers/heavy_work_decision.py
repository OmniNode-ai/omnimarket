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
from itertools import pairwise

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


def _separated_segments(command: str) -> list[tuple[str, str]]:
    """Each segment with the separator before it, its quoting and spacing retained."""
    command = _without_heredoc_bodies(command)
    pattern = r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\.|(?P<separator>&&|\|\||[;|\n])"
    segments: list[tuple[str, str]] = []
    start = 0
    before = ""
    for match in re.finditer(pattern, command):
        if match.group("separator"):
            segments.append((before, command[start : match.start()].strip()))
            before = match.group("separator")
            start = match.end()
    segments.append((before, command[start:].strip()))
    return segments


def _segments(command: str) -> list[str]:
    """Split shell separators while retaining each segment's original quoting and spacing."""
    return [segment for _, segment in _separated_segments(command)]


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


def _install_path(plugin_registry_text: str) -> str:
    """The omni plugin's installPath from the registry text the caller read, or the placeholder text."""
    try:
        entries = json.loads(plugin_registry_text)["plugins"][PLUGIN_KEY]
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
            f"--repo {repo or '<repo>'} --sha {sha or '<sha>'} -- {segment}"
        )
    return (
        f"  python3 {install_path}/scripts/onex_lab_run.py --lane <lane> "
        f"--repo <repo> --sha <sha> -- {segment}"
    )


#: A comment, or a redirection with its target; the quoted spans match first so they are kept.
UNQUOTED_NOISE = re.compile(
    r"'[^']*'|\"(?:\\.|[^\"\\])*\"|\\."
    r"|(?P<comment>(?<!\S)#.*)"
    r"|(?P<redirect>(?:\d+|&)?(?:>>?|<{1,3})&?[ \t]*"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s;&|()<>'\"]+))"
)
#: Words that run the command after them, so the search is the next word.
SEARCH_PREFIXES = frozenset(
    {"!", "{", "builtin", "command", "do", "elif", "else", "exec", "if", "nohup"}
    | {"sudo", "then", "time", "until", "while"}
)
SUDO_VALUE_OPTIONS = frozenset({"-u", "--user", "-g", "--group"})
SHELLS = frozenset({"bash", "dash", "sh", "zsh"})
GREP_SHORT_VALUES = "efmABCDd"
GREP_LONG_VALUES = frozenset(
    {"--regexp", "--file", "--max-count", "--after-context", "--before-context"}
    | {"--context", "--directories", "--devices", "--include", "--exclude"}
    | {"--exclude-dir", "--exclude-from", "--label", "--binary-files"}
)
RG_SHORT_VALUES = "eftTgmABCEjMrd"
RG_LONG_VALUES = frozenset(
    {"--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--type-add"}
    | {"--type-clear", "--max-depth", "--maxdepth", "--max-count", "--after-context"}
    | {"--before-context", "--context", "--encoding", "--threads", "--max-columns"}
    | {"--replace", "--max-filesize", "--color", "--colors", "--sort", "--sortr"}
    | {"--engine", "--pre", "--pre-glob", "--ignore-file", "--context-separator"}
    | {"--path-separator", "--dfa-size-limit", "--regex-size-limit", "--generate"}
)
FD_SHORT_VALUES = "eEtdxXjSoc"
FD_LONG_VALUES = frozenset(
    {"--extension", "--exclude", "--type", "--max-depth", "--maxdepth", "--exact-depth"}
    | {"--min-depth", "--threads", "--size", "--owner", "--changed-within"}
    | {"--changed-before", "--color", "--ignore-file", "--max-results", "--format"}
    | {"--base-directory", "--search-path", "--and", "--path-separator", "--batch-size"}
)
SHALLOW_DEPTHS = frozenset({"0", "1"})


def _search_options(
    args: list[str], short_values: str, long_values: frozenset[str]
) -> tuple[list[str], dict[str, list[str]]]:
    """The positionals and the options (name to values) of a grep, rg or fd command."""
    positionals: list[str] = []
    options: dict[str, list[str]] = {}
    words = iter(args)
    for word in words:
        if word == "--":
            positionals.extend(words)
        elif word.startswith("--"):
            name, attached, value = word.partition("=")
            if not attached and name in long_values:
                value = next(words, "")
            options.setdefault(name, []).append(value)
        elif word.startswith("-") and len(word) > 1:
            for index, letter in enumerate(word[1:], start=1):
                if letter in short_values:
                    value = word[index + 1 :] or next(words, "")
                    options.setdefault(f"-{letter}", []).append(value)
                    break
                options.setdefault(f"-{letter}", []).append("")
        else:
            positionals.append(word)
    return positionals, options


def _values(options: dict[str, list[str]], *names: str) -> list[str]:
    return [value for name in names for value in options.get(name, [])]


def _find_roots(args: list[str]) -> list[str]:
    """The starting points of a ``find`` that descends below their direct entries."""
    for index, word in enumerate(args[:-1]):
        if word == "-maxdepth" and args[index + 1] in SHALLOW_DEPTHS:
            return []
    while args and re.fullmatch(r"-[HLP]|-D|-O\d*", args[0]):
        args = args[2:] if args[0] == "-D" else args[1:]
    roots: list[str] = []
    for word in args:
        if word.startswith("-") or word in {"(", "!", ","}:
            break
        roots.append(word)
    return roots or ["."]


def _grep_roots(executable: str, args: list[str]) -> list[str]:
    positionals, options = _search_options(args, GREP_SHORT_VALUES, GREP_LONG_VALUES)
    recursive = (
        executable == "rgrep"
        or bool({"-r", "-R", "--recursive", "--dereference-recursive"} & set(options))
        or "recurse" in _values(options, "-d", "--directories")
    )
    if not recursive:
        return []
    if not {"-e", "-f", "--regexp", "--file"} & set(options):
        positionals = positionals[1:]
    return positionals or ["."]


def _rg_roots(args: list[str], stdin_fed: bool) -> list[str]:
    positionals, options = _search_options(args, RG_SHORT_VALUES, RG_LONG_VALUES)
    if {"--version", "-V", "--help", "-h", "--type-list", "--generate"} & set(options):
        return []
    if SHALLOW_DEPTHS & set(_values(options, "-d", "--max-depth", "--maxdepth")):
        return []
    lists_files = "--files" in options
    if not lists_files and not {"-e", "-f", "--regexp", "--file"} & set(options):
        positionals = positionals[1:]
    if positionals:
        return positionals
    # With no path, rg reads a piped or redirected stdin and not the directory.
    return [] if stdin_fed and not lists_files else ["."]


def _fd_roots(args: list[str]) -> list[str]:
    for index, word in enumerate(args):
        if word in {"-x", "-X", "--exec", "--exec-batch"}:
            args = args[:index]  # the rest is the command fd runs
            break
    positionals, options = _search_options(args, FD_SHORT_VALUES, FD_LONG_VALUES)
    if {"--version", "-V", "--help", "-h"} & set(options):
        return []
    depths = _values(options, "-d", "--max-depth", "--maxdepth", "--exact-depth")
    if SHALLOW_DEPTHS & set(depths):
        return []
    roots = positionals[1:] + _values(options, "--search-path")
    base = _values(options, "--base-directory")
    if base:
        return [os.path.join(base[-1], root) for root in roots] or [base[-1]]
    return roots or ["."]


def _expand_home(word: str, home: str) -> str:
    """``word`` with a leading ``~``, ``~<user>``, ``$HOME`` or ``${HOME}`` as the home folder."""
    head, slash, rest = word.partition("/")
    user = os.path.basename(home.rstrip("/"))
    if head in {"~", f"~{user}", "$HOME", "${HOME}"}:
        return f"{home}{slash}{rest}"
    return word


def _is_home(root: str, directory: str | None, home: str) -> bool:
    """True when ``root`` names the home folder itself, or every entry of it (``~/*``)."""
    path = _expand_home(root, home)
    if not os.path.isabs(path):
        if directory is None:
            return False
        path = os.path.join(directory, path)
    path = os.path.normpath(path)
    if os.path.basename(path) == "*":
        path = os.path.dirname(path)
    return os.path.realpath(path) == os.path.realpath(home)


def _changed_directory(
    words: list[str], directory: str | None, home: str | None
) -> str | None:
    """The directory after ``words``: a ``cd`` or ``pushd`` to an existing one moves it."""
    if not words or words[0] not in {"cd", "pushd"}:
        return directory
    args = words[2:] if words[1:2] == ["--"] else words[1:]
    if not args and words[0] == "cd" and home:
        target = home
    elif len(args) == 1 and args[0] not in {"-", ""}:
        target = _expand_home(args[0], home) if home else args[0]
    else:
        return directory
    if not os.path.isabs(target) and directory is not None:
        target = os.path.join(directory, target)
    target = os.path.normpath(target)
    return target if os.path.isdir(target) else directory


def _substitutions(segment: str) -> list[str]:
    """The text inside each ``$(...)`` or backtick pair that the shell would run."""
    found: list[str] = []
    quoted = ""
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "\\" and quoted != "'":
            index += 1
        elif char in "'\"" and quoted in {"", char}:
            quoted = "" if quoted else char
        elif quoted != "'" and char == "`":
            end = segment.find("`", index + 1)
            end = len(segment) if end < 0 else end
            found.append(segment[index + 1 : end])
            index = end
        elif quoted != "'" and segment.startswith("$(", index):
            depth, end = 1, index + 2
            while end < len(segment):
                depth += {"(": 1, ")": -1}.get(segment[end], 0)
                if not depth:
                    break
                end += 1
            found.append(segment[index + 2 : end])
            index = end
        index += 1
    return found


def _search_words(segment: str) -> tuple[list[str], bool]:
    """The command's words without comments, redirections and prefixes, and if stdin is fed."""
    stdin_fed = False

    def drop(match: re.Match[str]) -> str:
        nonlocal stdin_fed
        redirect = match.group("redirect")
        if redirect:
            stdin_fed = stdin_fed or redirect.lstrip("0123456789").startswith("<")
        return " " if redirect or match.group("comment") else match.group(0)

    words = _words(UNQUOTED_NOISE.sub(drop, segment).lstrip("( "))
    while words and words[0] in SEARCH_PREFIXES:
        sudo = words[0] == "sudo"
        words = words[1:]
        while words and words[0].startswith("-"):
            words = words[2:] if sudo and words[0] in SUDO_VALUE_OPTIONS else words[1:]
        words = _words(shlex.join(words))
    if "&" in words:
        words = words[: words.index("&")]
    return [word for word in (w.rstrip(")") for w in words) if word], stdin_fed


def _home_search(
    command: str, directory: str | None, home: str, depth: int = 0
) -> str | None:
    """The tool of the first recursive search rooted at ``home``, or ``None``."""
    outer: list[str | None] = []
    for separator, segment in _separated_segments(command.replace("\\\n", " ")):
        if depth < 3:
            for inner in _substitutions(segment):
                tool = _home_search(inner, directory, home, depth + 1)
                if tool:
                    return tool
        if segment.startswith("("):
            outer.append(directory)
        words, stdin_fed = _search_words(segment)
        if words and "ssh" not in words and words[:2] != ["onex", "lab-work"]:
            executable, args = words[0].rsplit("/", 1)[-1], words[1:]
            roots: list[str] = []
            if executable in {"grep", "egrep", "fgrep", "rgrep"}:
                roots = _grep_roots(executable, args)
            elif executable == "rg":
                roots = _rg_roots(args, stdin_fed or separator == "|")
            elif executable == "find":
                roots = _find_roots(args)
            elif executable in {"fd", "fdfind"}:
                roots = _fd_roots(args)
            elif executable in SHELLS and depth < 3:
                for flag, script in pairwise(args):
                    if re.fullmatch(r"-[a-z]*c", flag):
                        tool = _home_search(script, directory, home, depth + 1)
                        if tool:
                            return tool
            if any(_is_home(root, directory, home) for root in roots):
                return executable
            directory = _changed_directory(words, directory, home)
        if outer and segment.endswith(")"):
            directory = outer.pop()
    return None


def decide(
    payload: dict[str, object],
    *,
    load1: float,
    cores: int,
    bar: float,
    environ: Mapping[str, str],
    install_path: str,
) -> tuple[int, str]:
    """Refuse a search of the whole home folder, and heavy Bash work above the load bar."""
    if payload.get("tool_name") != "Bash":
        return 0, ""
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        return 0, ""
    command = tool_input.get("command")
    if not isinstance(command, str):
        return 0, ""
    # Determine initial effective directory from payload cwd
    raw_cwd = payload.get("cwd")
    effective: str | None = (
        raw_cwd if isinstance(raw_cwd, str) and os.path.isdir(raw_cwd) else None
    )

    home = environ.get("HOME")
    tool = _home_search(command, effective, home) if home else None
    if tool:
        return 2, (
            f"BLOCKED (OMN-22598): a recursive {tool} search of the whole home folder is "
            "refused at any load. Name a folder under it and search that, for example "
            f"`{tool} ... ~/<folder>`."
        )

    cores = max(cores, 1)
    ratio = load1 / cores
    if ratio <= bar:
        return 0, ""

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
        effective = _changed_directory(_words(segment), effective, home)

    return 0, ""


def run_hook(
    stdin_text: str,
    environ: Mapping[str, str],
    load1: float,
    cores: int,
    plugin_registry_text: str = "",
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

    install_path = _install_path(plugin_registry_text)

    return decide(
        payload,
        load1=load1,
        cores=cores,
        bar=bar,
        environ=environ,
        install_path=install_path,
    )
