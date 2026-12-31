# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The main session's Bash calls never stop on a prompt and never wait (shape rules, OMN-20893).

Shape rules, ported unchanged from the host's untracked ``foreground-bash-shape-guard.py``
(operator, 2026-10-08: "Why do you keep running bash calls that require permission? It locks the
foreground", then "Yes, do both"), for every main-session call:

* chaining outside quotes: ``;``, ``&&``, ``||``, a background ``&``, or a second line;
* ``cd`` or ``pushd`` as a command word (use absolute paths or ``git -C``);
* ``sleep`` as a command word; ``ssh`` or ``scp`` as a command word (lab probes belong to a lane
  or to ``/omni:lab-run``, whose ``--host`` reaches one named host).

RULING 2026-10-13T04:14:36Z lane=orchestrator-31d9 (OMN-20893, "So the hooks need fixing")
narrows the shape rules in two ways, and only in these two:

* A detached launch passes in every permission mode: one command whose only chaining operator is
  a single trailing ``&``, whose first command word (after env assignments) is ``nohup``, and
  whose stdout and stderr both go to a file (``> f 2>&1``, ``&> f`` or ``>f 2>f``). It is the one
  shell form that detaches, and the wait rule below sends a long job to the background.
* When the session's permission mode is ``bypassPermissions`` (and only then), ``;``, ``&&``,
  ``||`` and a second line are not refused, because nothing can stop on a prompt. A bare ``&``
  that is not the detached form above stays refused in every mode.

``cd``, ``pushd``, ``sleep``, ``ssh``, ``scp`` and every wait rule are unchanged in every mode, and
in a chain they are checked for every command of the chain, not only the first.

Wait rules (OMN-20893, RULING 2026-10-10T16:55:54Z: always on, in both access modes), for a
main-session call in an operator-facing session:

* ``wait`` or ``watch`` as a command word, ``tail -f`` / ``-F`` / ``--follow``;
* a ``--watch`` flag anywhere (``gh pr checks --watch``), ``gh run watch``, ``kubectl ... -w``;
* ``timeout N`` wrapping a command for more than two minutes;
* a Bash ``timeout`` parameter above two minutes.

Each refusal names the background Workflow as the place to wait. Subagent and workflow-lane calls
(``agent_id`` set) pass, and a headless session's calls are held to the shape rules only. Text
inside quotes is never parsed as shell.

RULING 2026-10-10T17:54:29Z also sends fetching to background lanes. In an operator-facing
main session, curl, wget, git fetch/pull/clone and the WebFetch/WebSearch tools are refused.
Local reads and a fully detached fetch remain available.

Heavy work (OMN-20893, 2026-12-03 ~14:10Z: inline python heredocs that scanned every session
transcript and a recursive grep over the projects folder ran under the default timeout and the
operator had to interrupt): an operator-facing main-session call is also refused for an inline
interpreter program (``python3 - <<``, ``python3 -c`` over 200 characters, ``node -e``), a
recursive scan of the home or session-transcript folder (``du`` without ``-d0``, ``find`` without
``-maxdepth``, ``grep -r`` or ``rg``), and a glob over ``*.jsonl`` transcripts. Each refusal names the
background Workflow. Single-file reads, ``gh`` and short scripts run by path stay admitted.
"""

from __future__ import annotations

import json
import re
import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from ..models.model_foreground_bash_request import ModelForegroundBashRequest
from ..models.model_hook_verdict import ModelHookVerdict
from ..models.model_landing_verb_request import ModelLandingVerbRequest

REFUSED_WORDS = {
    "cd": "use absolute paths or git -C instead of cd",
    "pushd": "use absolute paths or git -C instead of pushd",
    "sleep": "do not wait in the foreground; hand waiting to a lane or a background Workflow",
    "ssh": (
        "run lab probes from a lane or through /omni:lab-run"
        " (its --host option runs one command on one named host), not the foreground"
    ),
    "scp": "run lab copies from a lane, not the foreground",
}
PREFIX_WORDS = {"env", "time", "command", "nohup", "exec"}
BYPASS_MODE = "bypassPermissions"
BYPASS_CHAIN_OPS = frozenset({";", "&&", "||", "newline"})
DETACHED_FORM = "nohup <command> > <file> 2>&1 &"
SHAPE_GUARD = "operator_access_mode_foreground_bash_shape"
WAIT_GUARD = "operator_access_mode_foreground_wait"
FETCH_GUARD = "operator_access_mode_foreground_fetch"
HEAVY_GUARD = "operator_access_mode_foreground_heavy"
FETCH_TOOLS = frozenset({"WebFetch", "WebSearch"})
FETCH_REASON = (
    "BLOCKED (foreground fetch): fetching belongs to a background lane or Workflow;"
    " delegate the fetch and keep the foreground free for the operator."
)
HEAD = "BLOCKED (foreground Bash shape): "
TAIL = " Read files with the Read tool; give Bash one plain command with literal paths."

WAIT_HEAD = "BLOCKED (foreground wait, OMN-20893): "
WAIT_TAIL = (
    " The main session never blocks on a wait: launch a background Workflow that waits and"
    " reports back, and keep the foreground free for the operator."
)
WAIT_LIMIT_SECONDS = 120
TEXT_TOOLS = frozenset({"grep", "egrep", "rg", "echo", "printf", "sed", "awk", "cat"})
WAIT_WORDS = {
    "wait": "the shell wait builtin blocks the foreground",
    "watch": "watch re-runs a command until interrupted",
}


class Scan(NamedTuple):
    ops: list[str]  # chaining operators found outside quotes
    words: list[
        str
    ]  # the command word of every command, after env assignments and prefix words
    segments: list[
        str
    ]  # the text of every command, split at each operator, pipe and ``(``


def scan(command: str) -> Scan:
    """Scan one command line outside quotes."""
    ops: list[str] = []
    words: list[str] = []
    segments: list[str] = []
    seg_start = 0
    expect_word = True
    word = ""
    i, n = 0, len(command)
    quote = ""

    def cut(at: int, width: int) -> None:
        nonlocal seg_start
        segments.append(command[seg_start:at])
        seg_start = at + width

    def end_word() -> None:
        nonlocal word, expect_word
        if word:
            if expect_word:
                if "=" in word and not word.startswith("="):
                    pass  # an env assignment; the command word is still to come
                elif word in PREFIX_WORDS:
                    pass
                else:
                    words.append(word)
                    expect_word = False
            word = ""

    while i < n:
        c = command[i]
        if quote == "'":
            if c == "'":
                quote = ""
            word += c
            i += 1
            continue
        if quote == '"':
            if c == "\\" and i + 1 < n:
                word += command[i : i + 2]
                i += 2
                continue
            if c == '"':
                quote = ""
            word += c
            i += 1
            continue
        if c in "'\"":
            quote = c
            word += c
            i += 1
            continue
        if c == "\\" and i + 1 < n:
            if command[i + 1] == "\n":
                i += 2  # a line continuation is still one command
                continue
            word += command[i : i + 2]
            i += 2
            continue
        if c in " \t":
            end_word()
            i += 1
            continue
        if c == "\n":
            end_word()
            if command[i + 1 :].strip():
                ops.append("newline")
            cut(i, 1)
            expect_word = True
            i += 1
            continue
        two = command[i : i + 2]
        if two in ("&&", "||"):
            end_word()
            ops.append(two)
            cut(i, 2)
            expect_word = True
            i += 2
            continue
        if c == ";":
            end_word()
            ops.append(";")
            cut(i, 1)
            expect_word = True
            i += 1
            continue
        if c == "&":
            if two == "&>" or (i > 0 and command[i - 1] in "<>"):
                word += c  # a redirection such as &> or 2>&1
                i += 1
                continue
            end_word()
            ops.append("&")
            cut(i, 1)
            expect_word = True
            i += 1
            continue
        if c == "|":
            end_word()
            cut(i, 1)
            expect_word = True
            i += 1
            continue
        if c == "(":
            end_word()
            cut(i, 1)
            expect_word = True
            i += 1
            continue
        word += c
        i += 1
    end_word()
    cut(n, 0)
    return Scan(
        ops, words, [seg.strip().rstrip(")").strip() for seg in segments if seg.strip()]
    )


# ``[fd]>[>]target``, ``&>[>]target``; the target is empty when it is the next token
_REDIRECT = re.compile(r"^(?P<fd>[0-9]*|&)>>?(?P<target>.*)$")


def _files_for_both_streams(tokens: list[str]) -> bool:
    """True when, after the redirections in order, stdout and stderr both go to a file."""
    streams = {1: "", 2: ""}
    i = 0
    while i < len(tokens):
        match = _REDIRECT.match(tokens[i])
        i += 1
        if not match:
            continue
        target = match.group("target")
        if not target:
            if i >= len(tokens):
                return False
            target = tokens[i]
            i += 1
        fd = match.group("fd")
        fds = [1, 2] if fd == "&" else [int(fd or 1)]
        for n in (n for n in fds if n in streams):
            if target.startswith(
                "&"
            ):  # 2>&1: the stream copies what the other one now is
                source = target[1:]
                streams[n] = streams[int(source)] if source in ("1", "2") else ""
            else:
                streams[n] = target
    return bool(streams[1] and streams[2])


def is_detached_launch(command: str, scanned: Scan) -> bool:
    """One ``nohup`` command, a single trailing ``&``, stdout and stderr both sent to a file."""
    body = command.rstrip()
    if scanned.ops != ["&"] or len(scanned.words) != 1 or not body.endswith("&"):
        return False
    try:
        tokens = shlex.split(body[:-1], posix=False)
    except ValueError:
        return False
    while tokens and re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", tokens[0]):
        tokens = tokens[1:]
    return bool(tokens) and tokens[0] == "nohup" and _files_for_both_streams(tokens[1:])


def shape_problems(command: str, permission_mode: str = "") -> list[str]:
    scanned = scan(command)
    allowed_ops: frozenset[str] = frozenset()
    if is_detached_launch(command, scanned):
        allowed_ops = frozenset({"&"})
    elif permission_mode == BYPASS_MODE:
        allowed_ops = BYPASS_CHAIN_OPS
    ops = set(scanned.ops) - allowed_ops
    problems: list[str] = []
    if ops:
        problems.append(
            "chained commands ("
            + ", ".join(sorted(ops))
            + "); make one call per command"
        )
    if "&" in ops:
        problems.append(
            f"a background & is allowed only as one detached launch: {DETACHED_FORM}"
        )
    for w in scanned.words:
        base = w.rsplit("/", 1)[-1]
        if base in REFUSED_WORDS and REFUSED_WORDS[base] not in problems:
            problems.append(REFUSED_WORDS[base])
    return problems


def _duration_seconds(text: str) -> float | None:
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", text.strip())
    if not match:
        return None
    scale = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[match.group(2)]
    return float(match.group(1)) * scale


def _tokens(command: str) -> list[str]:
    try:
        return shlex.split(command, posix=True)
    except ValueError:
        return command.split()


def _options(tokens: list[str]) -> list[str]:
    """The option tokens of one command, up to a ``--`` terminator."""
    found: list[str] = []
    for token in tokens:
        if token == "--":
            break
        if token.startswith("-"):
            found.append(token)
    return found


def _follows(options: list[str]) -> bool:
    for option in options:
        if option.startswith("--follow"):
            return True
        if not option.startswith("--") and re.fullmatch(
            r"-[A-Za-z0-9]*[fF][A-Za-z0-9]*", option
        ):
            return True
    return False


def _timeout_duration(tokens: list[str]) -> str | None:
    """The DURATION operand of ``timeout [OPTION]... DURATION COMMAND``."""
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "--":
            return tokens[i + 1] if i + 1 < len(tokens) else None
        if token in {"-s", "--signal", "-k", "--kill-after"}:
            i += 2
            continue
        if token.startswith("-"):
            i += 1
            continue
        return token
    return None


def _stage_problems(stage: str) -> list[str]:
    tokens = _tokens(stage)
    while tokens and (
        re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", tokens[0]) or tokens[0] in PREFIX_WORDS
    ):
        tokens = tokens[1:]
    if not tokens:
        return []
    name = tokens[0].rsplit("/", 1)[-1]
    rest = tokens[1:]
    if name in TEXT_TOOLS:
        return []  # a search or print of the words, not a run of them
    problems: list[str] = []
    if name in WAIT_WORDS:
        problems.append(WAIT_WORDS[name])
    options = _options(rest)
    if any(t == "--watch" or t.startswith("--watch=") for t in options):
        problems.append("a --watch flag polls until the thing finishes")
    if name == "gh" and rest[:2] == ["run", "watch"]:
        problems.append("gh run watch polls until the run finishes")
    if name == "kubectl" and "-w" in options:
        problems.append("kubectl -w streams until interrupted")
    if name == "tail" and _follows(options):
        problems.append("tail -f follows a file until interrupted")
    if name == "timeout":
        duration = _timeout_duration(rest)
        seconds = _duration_seconds(duration) if duration else None
        if seconds is not None and seconds > WAIT_LIMIT_SECONDS:
            problems.append(f"timeout {duration} holds the foreground past two minutes")
        wrapped = rest[rest.index(duration) + 1 :] if duration in rest else []
        if wrapped:
            problems.extend(
                p for p in _stage_problems(shlex.join(wrapped)) if p not in problems
            )
    return problems


def wait_problems(command: str, timeout_ms: int | None) -> list[str]:
    problems: list[str] = []
    for stage in scan(command).segments:
        for problem in _stage_problems(stage):
            if problem not in problems:
                problems.append(problem)
    if timeout_ms is not None and timeout_ms > WAIT_LIMIT_SECONDS * 1000:
        problems.append(
            f"a Bash timeout of {timeout_ms // 1000} s holds the foreground past two minutes"
        )
    return problems


def _fetch_stage(stage: str) -> bool:
    tokens = _tokens(stage)
    while tokens and (
        re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", tokens[0]) or tokens[0] in PREFIX_WORDS
    ):
        tokens = tokens[1:]
    if not tokens:
        return False
    name = tokens[0].rsplit("/", 1)[-1]
    rest = tokens[1:]
    if name in {"curl", "wget"}:
        return True
    if name == "timeout":
        duration = _timeout_duration(rest)
        wrapped = rest[rest.index(duration) + 1 :] if duration in rest else []
        return bool(wrapped) and _fetch_stage(shlex.join(wrapped))
    if name != "git":
        return False
    # Git's global options precede the subcommand; option operands are not command words.
    i = 0
    while i < len(rest):
        word = rest[i]
        if word in {
            "-C",
            "-c",
            "--git-dir",
            "--work-tree",
            "--namespace",
            "--config-env",
        }:
            i += 2
        elif word == "--":
            i += 1
            break
        elif word.startswith("-"):
            i += 1
        else:
            break
    return i < len(rest) and rest[i] in {"fetch", "pull", "clone"}


HEAVY_HEAD = "BLOCKED (foreground heavy work, OMN-20893): "
HEAVY_TAIL = (
    " Hold no inline program or transcript scan in the main session: launch a background Workflow"
    " that runs it and reports back, or run a script by path; keep the foreground free for the"
    " operator."
)
INLINE_PROGRAM_CHARS = 200
PRINT_TOOLS = frozenset({"echo", "printf"})  # print the words, never run them
_INTERPRETER = re.compile(r"^(python[0-9.]*|pypy[0-9.]*)$")
_NODE = re.compile(r"^(node|nodejs|bun|deno)$")
_HOME_ROOT = re.compile(
    r"^(~|\$HOME|\$\{HOME\}|/|/home|/Users|/home/[^/]+|/Users/[^/]+)/*$"
)
_PROJECTS = re.compile(
    r"^(?:(?:~|\$HOME|\$\{HOME\}|/home/[^/]+|/Users/[^/]+)/\.claude/*$|(?:.*/)?\.claude/projects(?:/.*)?$)"
)
_NAME_FLAGS = frozenset(
    {
        "-name",
        "-iname",
        "-path",
        "-ipath",
        "-regex",
        "--include",
        "--exclude",
        "-g",
        "--glob",
    }
)
_GLOB_CHARS = "*?["


def _scan_root(path: str) -> bool:
    """The home folder, a folder above it, or the session-transcript (projects) folder."""
    if path.endswith("/*") and len(path) > 2:
        path = path[
            :-2
        ]  # a folder glob such as ``dir/*`` scans everything under the folder
    return bool(_HOME_ROOT.match(path) or _PROJECTS.match(path))


def _operands(rest: list[str]) -> list[str]:
    return [t for t in rest if t != "--" and not t.startswith("-")]


def _heredoc(tokens: list[str]) -> bool:
    return any(t.startswith("<<") and not t.startswith("<<<") for t in tokens)


def _interpreter_stage(tokens: list[str]) -> str:
    """The name of the inline program this command runs, or empty."""
    if not tokens:
        return ""
    name = tokens[0].rsplit("/", 1)[-1]
    rest = tokens[1:]
    if name == "uv" and "run" in rest:
        wrapped = list(rest[rest.index("run") + 1 :])
        while wrapped and wrapped[0].startswith("-"):
            wrapped = wrapped[1:]
        return _interpreter_stage(wrapped)
    if _NODE.match(name):
        if any(t in {"-e", "--eval", "-p", "--print"} for t in rest):
            return f"{name} -e"
        return ""
    if not _INTERPRETER.match(name):
        return ""
    if _heredoc(rest) or "-" in rest:
        return f"{name} - <<"
    for i, token in enumerate(rest):
        if token == "--":
            break
        if re.fullmatch(r"-[A-Za-z]*c", token) and i + 1 < len(rest):
            if len(rest[i + 1]) > INLINE_PROGRAM_CHARS:
                return f"{name} -c over {INLINE_PROGRAM_CHARS} chars"
            break
    return ""


def _recursive_scan(name: str, rest: list[str]) -> str:
    options = _options(rest)
    operands = _operands(rest)
    if name == "du":
        shallow = any(
            o in {"-d0", "--max-depth=0"}
            or (o in {"-d", "--max-depth"} and operands[:1] == ["0"])
            for o in options
        )
        if not shallow and any(_scan_root(t) for t in operands):
            return "du over the home or transcript folder without -d0"
    if name == "find":
        roots: list[str] = []
        for token in rest:
            if token.startswith("-") or token in {"!", "(", ")"}:
                break
            roots.append(token)
        if not any(t in {"-maxdepth", "-mindepth"} for t in rest) and any(
            _scan_root(t) for t in roots
        ):
            return "find over the home or transcript folder without -maxdepth"
    if name in {"grep", "egrep", "fgrep"}:
        recursive = any(
            o in {"--recursive", "--dereference-recursive"}
            or re.fullmatch(r"-[A-Za-z]*[rR][A-Za-z]*", o) is not None
            for o in options
        )
        if recursive and any(_scan_root(t) for t in operands):
            return "recursive grep over the home or transcript folder"
    if name == "rg" and any(_scan_root(t) for t in operands):
        return "rg over the home or transcript folder"
    return ""


def _transcript_glob(tokens: list[str]) -> bool:
    for i, token in enumerate(tokens):
        if not token.endswith(".jsonl") or not any(c in token for c in _GLOB_CHARS):
            continue
        if i > 0 and tokens[i - 1] in _NAME_FLAGS:
            continue
        if i > 0 and tokens[i - 1].startswith(("--include", "--glob")):
            continue
        return True
    return False


def heavy_problems(command: str) -> list[str]:
    """Inline programs, recursive scans of the home or transcript folder, transcript globs."""
    problems: list[str] = []
    for stage in scan(command).segments:
        tokens = _tokens(stage)
        heredoc = _heredoc(tokens)
        while tokens and (
            re.match(r"^[A-Za-z_][A-Za-z_0-9]*=", tokens[0])
            or tokens[0] in PREFIX_WORDS
        ):
            tokens = tokens[1:]
        if tokens:
            name = tokens[0].rsplit("/", 1)[-1]
            found = [] if name in PRINT_TOOLS else [_interpreter_stage(tokens)]
            if name not in PRINT_TOOLS:
                found.append(_recursive_scan(name, tokens[1:]))
                if _transcript_glob(tokens[1:]):
                    found.append("a glob over *.jsonl session transcripts")
            for problem in found:
                if problem and problem not in problems:
                    problems.append(problem)
        if heredoc:
            break  # what follows is the heredoc body, not shell
    return problems


# The lanes that may land are the list at ``landing_lanes`` of this node's record in the settings
# store, read from the snapshot the store refresh keeps on each host.
_LANES_SETTING = "node_operator_access_mode_effect/landing_lanes"
_LANES_RECORD = "node_operator_access_mode_effect/overlay.yaml"
_LANES_KEY = "landing_lanes:"
_LANE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# The name the stored list uses for the operator's orchestrator session, whose lane name changes
# with each session. No declared or sidecar lane takes it.
_ORCHESTRATOR_SESSION = "orchestrator-session"
OPTIN_DIR_ENV = "ONEX_SESSION_OPTIN_DIR"
OPTIN_ENV = "ONEX_SESSION_OPTIN"
OPTIN_TOKEN = re.compile(r"^[A-Za-z0-9._-]+$")
_KEYWORDS = frozenset(
    {"if", "then", "else", "do", "while", "until", "!", "{", "}", "fi", "done", "esac"}
)
_WRAPPERS = frozenset(
    {
        "env",
        "command",
        "exec",
        "nohup",
        "time",
        "timeout",
        "nice",
        "xargs",
        "sudo",
        "stdbuf",
    }
)
_SHELLS = frozenset({"bash", "sh", "zsh"})
_TARGETS = _SHELLS | {"eval"}  # and gh itself
_VALUED_LONG_OPTIONS = frozenset({"--rcfile", "--init-file"})
# The guarded subcommands: two words each, then the flag that makes one guarded, if any.
_GUARDED = (("pr", "merge"), ("run", "rerun"), ("pr", "checks", "--watch"))


def _verb_name(verb: tuple[str, ...]) -> str:
    return f"gh {' '.join(verb)}"


class _Command(NamedTuple):
    words: list[str]  # quotes removed, redirections left out
    stdin: list[str]  # heredoc bodies and here-strings fed to it


class _UnterminatedError(ValueError):
    """A quote or substitution that never closes."""


class _ShellReader:
    """Every simple command a command text runs, nested substitutions included."""

    def __init__(self, text: str, commands: list[_Command]) -> None:
        self.text = text
        self.pos = 0
        self.commands = commands
        self.current = _Command([], [])
        self.word: str | None = None
        self.quoted = False  # the current word holds a quote or escape
        self.target = ""  # the redirection operator the next word belongs to
        self.heredocs: list[tuple[str, bool, bool, list[str]]] = []

    def read(self, closer: str = "") -> None:
        """Read commands up to ``closer`` (the ``)`` of a substitution) or the end."""
        depth = 0
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if self._starts("\\\n"):
                self.pos += 2
            elif char in " \t\r":
                self.pos += 1
                self._end_word()
            elif char == "#" and self.word is None:
                end = self.text.find("\n", self.pos)
                self.pos = len(self.text) if end == -1 else end
            elif char == "\n":
                self.pos += 1
                self._end_command()
                self._read_heredocs()
            elif self._starts("((") and self.word is None and self._arithmetic(2):
                continue
            elif char in "<>" and self.text[self.pos + 1 : self.pos + 2] == "(":
                self.pos += 2
                self._nested()
            elif char in "<>" or self._starts("&>"):
                self._redirection()
            elif char in ";&|()":
                self.pos += 1
                self._end_command()
                if char == ")" and closer and depth == 0:
                    return
                depth += {"(": 1, ")": -1}.get(char, 0)
            else:
                self._piece()
        self._end_command()
        if closer:
            raise _UnterminatedError

    def _starts(self, prefix: str) -> bool:
        return self.text.startswith(prefix, self.pos)

    def _add(self, text: str) -> None:
        self.word = (self.word or "") + text

    def _end_word(self) -> None:
        word, self.word = self.word, None
        quoted, self.quoted = self.quoted, False
        if word is None:
            return
        operator, self.target = self.target, ""
        if operator in ("<<", "<<-"):
            body = self.current.stdin
            self.heredocs.append((word, operator == "<<-", quoted, body))
        elif operator == "<<<":
            self.current.stdin.append(word)
        elif not operator and (word or quoted):
            self.current.words.append(word)  # an unquoted empty expansion is no word

    def _end_command(self) -> None:
        self._end_word()
        self.target = ""
        if self.current.words or self.current.stdin or self.heredocs:
            self.commands.append(self.current)
        self.current = _Command([], [])

    def _redirection(self) -> None:
        if self.word is not None and self.word.isdigit() and not self.quoted:
            self.word = None  # the file descriptor of ``2>``
        self._end_word()
        for operator in ("<<<", "<<-", "<<", "&>>", ">>", "<>", ">&", "<&", ">|", "&>"):
            if self._starts(operator):
                break
        else:
            operator = self.text[self.pos]
        self.pos += len(operator)
        self.target = operator

    def _read_heredocs(self) -> None:
        pending, self.heredocs = self.heredocs, []
        for delimiter, strip_tabs, quoted, stdin in pending:
            lines: list[str] = []
            while self.pos < len(self.text):
                end = self.text.find("\n", self.pos)
                end = len(self.text) if end == -1 else end
                line = self.text[self.pos : end]
                self.pos = end + 1
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
                lines.append(line)
            body = "\n".join(lines)
            stdin.append(body)
            if not quoted:
                _ShellReader(body, self.commands).expansions()

    def expansions(self) -> None:
        """Run the substitutions of text in which quotes and ``#`` mean nothing."""
        while self.pos < len(self.text):
            if self.text[self.pos] == "\\":
                self.pos += 2
            elif not self._substitution():
                self.pos += 1

    def _piece(self) -> None:
        """One quoted span, escape, substitution or plain character of a word."""
        char = self.text[self.pos]
        if char == "\\":
            self.quoted = True
            self._add(self.text[self.pos + 1 : self.pos + 2])
            self.pos += 2
        elif char == "'" or self._starts("$'"):
            self._single_quoted()
        elif char == '"':
            self.quoted = True
            self.pos += 1
            self._add("")
            self._until('"')
        elif not self._substitution():
            self._add(char)
            self.pos += 1

    def _single_quoted(self) -> None:
        escapes = self.text[self.pos] == "$"
        self.pos += 2 if escapes else 1
        self.quoted = True
        self._add("")
        while self.pos < len(self.text) and self.text[self.pos] != "'":
            if escapes and self.text[self.pos] == "\\":
                char = self.text[self.pos + 1 : self.pos + 2]
                self._add({"n": "\n", "t": "\t"}.get(char, char))
                self.pos += 2
            else:
                self._add(self.text[self.pos])
                self.pos += 1
        if self.pos >= len(self.text):
            raise _UnterminatedError
        self.pos += 1

    def _until(self, closer: str) -> None:
        """The inside of ``"..."`` or ``${...}``, past its closer."""
        while self.pos < len(self.text):
            char = self.text[self.pos]
            if char == closer:
                self.pos += 1
                return
            if char == "\\":
                following = self.text[self.pos + 1 : self.pos + 2]
                if following != "\n":
                    self._add(following if following in '$`"\\' else char + following)
                self.pos += 2
            elif closer == "}" and char in "'\"":
                self._piece()
            elif not self._substitution():
                self._add(char)
                self.pos += 1
        raise _UnterminatedError

    def _substitution(self) -> bool:
        """Consume ``$(...)``, ``$((...))``, ``${...}`` or backticks at the cursor."""
        if self._starts("$((") and self._arithmetic(3):
            return True
        if self._starts("$("):
            self.pos += 2
            self._add("")
            self._nested()
        elif self._starts("${"):
            self.pos += 2
            self._add("${")
            self._until("}")
            self._add("}")
        elif self._starts("`"):
            self._backticks()
        else:
            return False
        return True

    def _nested(self) -> None:
        inner = _ShellReader(self.text, self.commands)
        inner.pos = self.pos
        inner.read(closer=")")
        self.pos = inner.pos

    def _backticks(self) -> None:
        end = self.pos + 1
        while end < len(self.text) and self.text[end] != "`":
            end += 2 if self.text[end] == "\\" else 1
        if end >= len(self.text):
            raise _UnterminatedError
        script = re.sub(r"\\([$`\\])", r"\1", self.text[self.pos + 1 : end])
        self.pos = end + 1
        self._add("")
        _ShellReader(script, self.commands).read()

    def _arithmetic(self, width: int) -> bool:
        """Consume arithmetic; ``<<`` inside it is a shift.

        The ``)`` matching the second ``(`` must be followed at once by ``)``, or these
        are two parentheses, as in ``((a) && (b))``.
        """
        depth, end = 1, self.pos + width
        while end < len(self.text):
            char = self.text[end]
            if char == "\\":
                end += 2
            elif char in "'\"":
                closing = self.text.find(char, end + 1)
                if closing == -1:
                    return False
                end = closing + 1
            else:
                depth += {"(": 1, ")": -1}.get(char, 0)
                end += 1
                if depth == 0:
                    break
        if depth or self.text[end : end + 1] != ")":
            return False
        _ShellReader(self.text[self.pos + width : end - 1], self.commands).expansions()
        self.pos = end + 1
        self._add("")
        return True


def session_opted_in(session_id: str, environ: Mapping[str, str]) -> bool:
    """Whether this session opted in to session start (OMN-21149, operator ruling).

    Session start is optional and manual: the session-start skill writes the session's id to the
    shared marker directory, or the session was launched with ONEX_SESSION_OPTIN=1;
    ONEX_SESSION_OPTIN=0 keeps it out. The default is out.
    """
    decided = environ.get(OPTIN_ENV, "").strip().lower()
    if decided in {"1", "on", "true"}:
        return True
    if decided in {"0", "off", "false"}:
        return False
    if not OPTIN_TOKEN.match(session_id):
        return False
    override = environ.get(OPTIN_DIR_ENV, "").strip()
    home = environ.get("HOME", "").strip()
    if override:
        directory = Path(override)
    elif home:
        directory = Path(home) / ".local" / "state" / "onex" / "session-opt-in"
    else:
        return False
    return (directory / session_id).is_file()


class HandlerForegroundBashGuard:
    """Refuse a main-session Bash call that can prompt, chain or wait, and landing verbs."""

    def handle(self, request: ModelForegroundBashRequest) -> ModelHookVerdict:
        verdict = (
            self._main_session_rules(request)
            if request.main_session
            else ModelHookVerdict.allow()
        )
        # OMN-19856: the landing verbs are refused in every session and lane the store
        # does not list.
        landing = self._landing_verdict(
            ModelLandingVerbRequest(
                command=request.command,
                payload=request.payload,
                environ=request.environ,
                operator_session=request.main_session and request.operator_facing,
            )
        )
        if landing.allowed:
            return verdict
        if verdict.allowed:
            return landing
        # Both refuse (a main-session --watch): the refusal still has to name the handoff.
        return ModelHookVerdict.refuse(
            f"{landing.reason} {verdict.reason}",
            guard=landing.guard,
            reason_class=landing.reason_class,
        )

    def _main_session_rules(
        self, request: ModelForegroundBashRequest
    ) -> ModelHookVerdict:
        if request.tool_name in FETCH_TOOLS:
            return (
                ModelHookVerdict.refuse(FETCH_REASON, FETCH_GUARD, "foreground-fetch")
                if request.operator_facing
                else ModelHookVerdict.allow()
            )
        shape = shape_problems(request.command, request.permission_mode)
        if shape:
            return ModelHookVerdict.refuse(
                HEAD + "; ".join(shape) + "." + TAIL,
                SHAPE_GUARD,
                "foreground-bash-shape",
            )
        if request.operator_facing:
            if not is_detached_launch(request.command, scan(request.command)) and any(
                _fetch_stage(stage) for stage in scan(request.command).segments
            ):
                return ModelHookVerdict.refuse(
                    FETCH_REASON, FETCH_GUARD, "foreground-fetch"
                )
            waits = wait_problems(request.command, request.timeout_ms)
            if waits:
                return ModelHookVerdict.refuse(
                    WAIT_HEAD + "; ".join(waits) + "." + WAIT_TAIL,
                    WAIT_GUARD,
                    "foreground-wait",
                )
            heavy = heavy_problems(request.command)
            if heavy:
                return ModelHookVerdict.refuse(
                    HEAVY_HEAD + "; ".join(heavy) + "." + HEAVY_TAIL,
                    HEAVY_GUARD,
                    "foreground-heavy",
                )
        return ModelHookVerdict.allow()

    @classmethod
    def _landing_verdict(cls, request: ModelLandingVerbRequest) -> ModelHookVerdict:
        verb = cls._find(request.command)
        if not verb:
            return ModelHookVerdict.allow()
        lane = cls._lane(request)
        stored = cls._stored_lanes(request.environ.get("HOME", "").strip())
        if lane in stored:
            return ModelHookVerdict.allow()
        listed = "lists" if stored else "holds no value on this host for"
        return ModelHookVerdict.refuse(
            f"BLOCKED (OMN-19856): {verb} is only for the lanes the settings store {listed} "
            f"{_LANES_SETTING}; lane {lane or 'unresolved'} hands the PR over with "
            "/omni:pr-handoff.",
            guard="handler_landing_verb_guard.py",
            reason_class="landing-verb-outside-landing-lane",
        )

    @staticmethod
    def _stored_lanes(home: str) -> frozenset[str]:
        """The block list under ``landing_lanes`` in the host's store snapshot, else nothing."""
        if not home:
            return frozenset()
        record = (
            Path(home) / ".local" / "state" / "onex" / "overlay-store" / _LANES_RECORD
        )
        try:
            lines = record.read_text("utf-8").splitlines()
        except (OSError, UnicodeError):
            return frozenset()
        if _LANES_KEY not in lines:
            return frozenset()
        names: set[str] = set()
        for line in lines[lines.index(_LANES_KEY) + 1 :]:
            if not line.startswith("- "):
                break
            if _LANE_NAME.fullmatch(line[2:]):
                names.add(line[2:])
        return frozenset(names)

    @staticmethod
    def _lane(request: ModelLandingVerbRequest) -> str:
        """A subagent's spawn sidecar name, else the launcher-declared lane, else the role
        of the operator's session that ran session start."""
        payload = request.payload
        agent_id = payload.get("agent_id")
        transcript = payload.get("transcript_path")
        session_id = payload.get("session_id")
        name = ""
        if agent_id and isinstance(transcript, str) and isinstance(session_id, str):
            sidecar = Path(transcript).parent / session_id / "subagents"
            try:
                text = (sidecar / f"agent-{agent_id}.meta.json").read_text("utf-8")
                data: object = json.loads(text)
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and isinstance(data.get("name"), str):
                name = str(data["name"])
        lane = name or request.environ.get("ONEX_LANE", "").strip()
        if lane == _ORCHESTRATOR_SESSION:
            return ""
        if (
            not lane
            and request.operator_session
            and session_opted_in(str(session_id or ""), request.environ)
        ):
            return _ORCHESTRATOR_SESSION
        return lane

    @classmethod
    def _is_assignment(cls, tok: str) -> bool:
        return bool(re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok))

    @classmethod
    def _skip_wrapper(cls, tokens: list[str], idx: int) -> int:
        while idx < len(tokens):
            tok = tokens[idx]
            base = tok.rsplit("/", 1)[-1]
            if base in _KEYWORDS:
                idx += 1
                continue
            if cls._is_assignment(tok):
                idx += 1
                continue
            if base in _WRAPPERS:
                # A wrapper's flags may take values (``xargs -n 1``, ``sudo -u bot``), so go on
                # to the first later word that is a command this guard reads.
                for later in range(idx + 1, len(tokens)):
                    name = tokens[later].rsplit("/", 1)[-1]
                    if name == "gh" or name in _TARGETS:
                        return later
                return len(tokens)
            break
        return idx

    @classmethod
    def _gh_verb(cls, args: list[str]) -> str:
        # args after gh; skip -R/--repo anywhere between words
        words: list[str] = []
        i = 0
        while i < len(args):
            tok = args[i]
            if tok in ("-R", "--repo"):
                i += 2
                continue
            if tok.startswith("--repo="):
                i += 1
                continue
            words.append(tok)
            i += 1
        for verb in _GUARDED:
            group, action, *flags = verb
            if words[:2] == [group, action] and all(
                {flag, f"{flag}=true"} & set(words[2:]) for flag in flags
            ):
                return _verb_name(verb)
        return ""

    @classmethod
    def _check_simple(cls, command: _Command) -> str:
        tokens = command.words
        idx = cls._skip_wrapper(tokens, 0)
        if idx >= len(tokens):
            return ""
        base = tokens[idx].rsplit("/", 1)[-1]
        if base in _SHELLS:
            scripts = cls._shell_scripts(tokens[idx + 1 :], command.stdin)
            return next(filter(None, map(cls._find, scripts)), "")
        if base == "eval":
            return cls._find(" ".join(tokens[idx + 1 :]))
        if base == "gh":
            return cls._gh_verb(tokens[idx + 1 :])
        return ""

    @staticmethod
    def _shell_scripts(args: list[str], stdin: list[str]) -> list[str]:
        """The text a shell run with ``args`` executes inline."""
        command_string = False
        i = 0
        while i < len(args) and args[i][:1] in ("-", "+") and args[i] != "--":
            option = args[i]
            if option in _VALUED_LONG_OPTIONS:
                i += 1  # the file name is its value
            elif not option.startswith("--"):
                command_string = command_string or "c" in option[1:]
                if option[-1] in "oO":
                    i += 1  # the option name is its value
            i += 1
        if i < len(args) and args[i] == "--":
            i += 1
        if command_string:
            return args[i : i + 1]
        return [] if i < len(args) else stdin

    @classmethod
    def _find(cls, command: str) -> str:
        commands: list[_Command] = []
        try:
            _ShellReader(command, commands).read()
        except (_UnterminatedError, RecursionError):
            names = map(_verb_name, _GUARDED)
            return next((name for name in names if name in command), "")
        return next(filter(None, map(cls._check_simple, commands)), "")
