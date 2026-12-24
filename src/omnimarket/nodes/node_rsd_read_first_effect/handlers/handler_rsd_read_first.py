# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run each criterion's falsifier on the default branch head, and read it as met only when a test ran and passed.

A run that executed a test's own handler in place of a node handler is not met either (``rsd_stand_in_watch``).
Every doubt answers PROCEED: the job then does its work as it would have. A command is never given to a shell; it is
split into an argv that must start with an allowed pytest runner and carry only the arguments listed here.
A command written without backticks ends at the first word a pytest command cannot hold, and one that cannot be cut
without doubt is not run. Every known spelling of pytest is run with an allowed runner, never with the written one.
"""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.nodes.node_rsd_read_first_effect.models import (
    EnumReadFirstVerdict,
    ModelReadFirstReading,
    ModelReadFirstRequest,
    ModelReadFirstResult,
    ModelReadFirstSettings,
)
from omnimarket.occ_criterion_units import DEFAULT_CRITERION_POLICY, criterion_units

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

NODE_NAME = "node_rsd_read_first_effect"
_PACKAGE = f"omnimarket.nodes.{NODE_NAME}"

_FLAGS = frozenset(
    [
        "-q",
        "--quiet",
        "-v",
        "-vv",
        "--verbose",
        "-x",
        "--exitfirst",
        "-s",
        "--no-cov",
        "--no-header",
        "-l",
        "--strict-markers",
    ]
)
_VALUED = frozenset(
    ["-k", "-m", "-n", "--tb", "--maxfail", "-r", "--timeout", "--dist", "-p"]
)
_ATTACHED = ("-k", "-m", "-n", "-r", "-p")
_DROPPED_ENV = ("VIRTUAL_ENV", "PYTHONPATH", "PYTEST_ADDOPTS", "PYTEST_PLUGINS")
# The plugin each run loads to read which stand-ins ran (OMN-28221), and the file it writes beside the report.
_WATCH_PLUGIN = "rsd_stand_in_watch"
_WATCH_SUFFIX = ".standins"
_TAIL_LINES = 20
_TAIL_CHARS = 2000
# A word of a plain command: quoted parts stay whole; a comma, an opening parenthesis or a lone quote ends it.
_WORD = re.compile(r"""(?:"[^"]*"|'[^']*'|[^\s"',(])+|\S""")
_PROSE_WORDS = frozenset(["fails", "failing", "passes", "which", "where", "with"])
# The ways a criterion writes the pytest runner. None of them is started as written.
_SPELLING = re.compile(
    r"(?:env\s+-u\s+PYTHONPATH\s+)?"
    r"(?:uv\s+run\s+(?:--frozen\s+)?(?:python\s+-m\s+)?pytest|(?:python3?\s+-m\s+)?pytest)"
    r"(?![^\s,(])"
)
# What no pytest command holds: a pipe, a redirection, a list of commands, a variable.
_SHELL = re.compile(r"\$|;|\||&&|(?:^|\s)(?:\d?>|<\s|&(?:\s|$))")
_OTHER_COMMANDS = frozenset(
    [
        "pytest",
        "gh",
        "git",
        "onex",
        "uv",
        "python",
        "python3",
        "kubectl",
        "curl",
        "psql",
        "docker",
        "bash",
    ]
)
_FURTHER_STEP = re.compile(r"\b(?:plus|then)\b|, or the\b")


class _ProceedError(Exception):
    """The one reason the job goes on to do its work."""


def load_read_first_settings(
    environ: Mapping[str, str] | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelReadFirstSettings:
    """The contract defaults, each field replaced by the settings store's when its record holds one.

    ``store`` is the injected store; with none, the process's declared store. No store, or no record of this node,
    leaves the contract default. A declared store that cannot be built or does not answer raises.
    """
    contract = yaml.safe_load(
        resources.files(_PACKAGE).joinpath("contract.yaml").read_text(encoding="utf-8")
    )
    default = ModelReadFirstSettings.model_validate(contract["overlay"]["defaults"])
    # The process's own inputs name the settings store; no setting of this node is read from them.
    env = scrub_git_location_env() if environ is None else environ
    chosen = store if store is not None else resolve_declared_overlay_store(env)
    if chosen is None:
        return default
    override = load_store_setting(
        NODE_NAME,
        ModelReadFirstSettings,
        env,
        store=chosen,
        default=ModelReadFirstSettings(),
    )
    return default.model_copy(update=override.model_dump(exclude_none=True))


def _test_runners(
    runners: tuple[tuple[str, ...], ...],
) -> list[tuple[str, ...]]:
    return [tuple(r) for r in runners if "pytest" in r]


def _left_out(rest: str) -> bool:
    """Whether the text outside a command looks like it still belongs to it, or holds another step."""
    # A backtick span that is not a command may hold any sign, so shell signs are read outside the spans.
    if _SHELL.search(re.sub(r"`[^`]*`", " ", rest)) or _FURTHER_STEP.search(rest):
        return True
    words = [word.strip("\"'`.,;:()") for word in rest.split()]
    if any(
        word in _OTHER_COMMANDS
        or re.match(r"--?[A-Za-z]", word)
        or (_is_path(word) and word != "tests")
        for word in words
    ):
        return True
    skipped = _PROSE_WORDS | {"", "--", "and"}
    return next((word for word in words if word not in skipped), "") == "tests"


def _is_path(word: str) -> bool:
    """Whether a word is a test path or a test id."""
    return "/" in word or "::" in word or word.endswith(".py") or word == "tests"


def _runner_end(text: str, runners: tuple[tuple[str, ...], ...]) -> int | None:
    """Where the runner that opens ``text`` ends: a known spelling of pytest, or an allowed runner."""
    spelled = _SPELLING.match(text)
    if spelled:
        return spelled.end()
    for runner in _test_runners(runners):
        opening = re.match(r"\s+".join(map(re.escape, runner)) + r"(?!\S)", text)
        if opening:
            return opening.end()
    return None


def _as_run(command: str, runners: tuple[tuple[str, ...], ...]) -> str:
    """The command with its spelling of pytest replaced by the first allowed pytest runner."""
    spelled = _SPELLING.match(command)
    allowed = _test_runners(runners)
    if not spelled or not allowed:
        return command
    return " ".join(allowed[0]) + command[spelled.end() :]


def _names_an_entry(rest: str, worktree: Path) -> bool:
    """Whether the word after a cut is a file or directory of the worktree, written without any sign of a path."""
    words = (word.strip("\"'`.,;:()") for word in rest.split())
    word = next((word for word in words if word not in ("", "--", "and")), "")
    return bool(word) and (worktree / word).exists()


def _plain_command(
    label: str,
    falsifier: str,
    runners: tuple[tuple[str, ...], ...],
    worktree: Path,
) -> str | None:
    """The command a falsifier without backticks starts with, or ``None`` when it starts with no pytest runner."""
    start = _runner_end(falsifier, runners)
    if start is None:
        return None
    doubt = _ProceedError(
        f"{label}: the command cannot be cut from the prose without doubt"
    )
    end = start
    valued = ""  # the flag whose value is the next word
    filtered = False  # the last word taken is the value of -k or -m
    paths = 0
    for match in _WORD.finditer(falsifier, start):
        word = match.group()
        spaced = falsifier[match.start() - 1].isspace()
        if word in ('"', "'"):
            raise doubt
        if word == ",":
            if falsifier[match.end() : match.end() + 1].strip():
                raise doubt
            break
        if word == "(":
            if not spaced:
                raise doubt
            break
        name, separator, _ = word.partition("=")
        if valued:
            if word in _PROSE_WORDS or word in ("--", "on", "at", "or", "and", "not"):
                raise doubt
            filtered, valued = valued in ("-k", "-m"), ""
        elif word in _VALUED:
            filtered, valued = False, word
        elif (word.startswith(_ATTACHED) and len(word) > 2) or (
            separator and name in _VALUED
        ):
            filtered = word.startswith(("-k", "-m"))
        elif word in _FLAGS:
            filtered = False
        elif _is_path(word):
            filtered = False
            paths += 1
        else:
            break
        end = match.end()
    rest = falsifier[end:]
    following = rest.split()[:1]
    if (
        valued
        or (filtered and following and following[0] in ("or", "and", "not"))
        or _SHELL.search(falsifier[:end])
        or _left_out(rest)
        or _names_an_entry(rest, worktree)
    ):
        raise doubt
    if not paths:
        raise _ProceedError(f"{label}: the command names no test file")
    return falsifier[:end]


def _commands(
    label: str,
    falsifier: str,
    runners: tuple[tuple[str, ...], ...],
    worktree: Path,
) -> tuple[str, ...]:
    """The commands of one falsifier as written: the one it starts with, else its backtick spans."""
    plain = _plain_command(label, falsifier, runners, worktree)
    if plain:
        return (plain,)
    spans = tuple(re.findall(r"`([^`]+)`", falsifier))
    if not spans:
        raise _ProceedError(f"{label}: no runnable command in the falsifier")
    for span in spans:
        start = _runner_end(span, runners)
        if start is None:
            raise _ProceedError(f"{label}: `{span}` is not an allowed test runner")
        if not any(_is_path(word) for word in span[start:].split()):
            raise _ProceedError(f"{label}: the command names no test file")
    if _left_out(re.sub(r"`[^`]+`", " ", falsifier)):
        raise _ProceedError(
            f"{label}: the command cannot be cut from the prose without doubt"
        )
    return spans


def _quoted_criteria(
    request: ModelReadFirstRequest,
    runners: tuple[tuple[str, ...], ...],
) -> list[tuple[str, tuple[str, ...]]]:
    """Each requested label with the commands of its falsifier, as written."""
    try:
        text = Path(request.criteria_file).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise _ProceedError(
            f"the criteria file could not be read ({type(exc).__name__})"
        ) from None
    tickets = re.findall(r"(?m)^\W*ticket-criteria:\s*(\S+)", text)
    if tickets and request.ticket not in tickets:
        raise _ProceedError(
            f"the criteria file quotes no criterion of {request.ticket}"
        )
    body = "\n".join(re.sub(r"^\s*>\s?", "", line) for line in text.splitlines())
    units = criterion_units(f"## Acceptance criteria\n{body}", DEFAULT_CRITERION_POLICY)
    found: list[tuple[str, tuple[str, ...]]] = []
    for label in request.labels:
        matching = [u for u in units if (u.label or "").lower() == label.lower()]
        if len(matching) != 1:
            count = "no" if not matching else "more than one"
            raise _ProceedError(f"{label}: {count} quoted criterion line")
        spans = _commands(
            label,
            matching[0].falsifier or "",
            runners,
            Path(request.worktree),
        )
        found.append((label, spans))
    return found


def _git(worktree: Path, deadline: float, *args: str) -> str | None:
    seconds = max(deadline - time.monotonic(), 1.0)
    try:
        done = subprocess.run(
            ["git", "-C", str(worktree), *args],
            capture_output=True,
            text=True,
            check=False,
            env=scrub_git_location_env(),
            timeout=seconds,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _default_branch_head(worktree: Path, deadline: float) -> str:
    status = _git(
        worktree, deadline, "status", "--porcelain", "--untracked-files=normal"
    )
    if status != "":
        raise _ProceedError("the worktree is not clean, or git could not read it")
    head = _git(worktree, deadline, "rev-parse", "HEAD")
    default = _git(
        worktree, deadline, "rev-parse", "--verify", "refs/remotes/origin/HEAD"
    )
    if head is None or head != default:
        raise _ProceedError(
            "the worktree is not at the default branch head (origin/HEAD)"
        )
    return head


def _argv(
    label: str,
    command: str,
    runners: tuple[tuple[str, ...], ...],
    worktree: Path,
) -> list[str]:
    """The command as an argv, or the reason it is not run."""
    try:
        argv = shlex.split(command)
    except ValueError:
        argv = []
    prefixes = [r for r in _test_runners(runners) if tuple(argv[: len(r)]) == r]
    if not prefixes:
        raise _ProceedError(f"{label}: `{command}` is not an allowed test runner")
    rest = iter(argv[max(len(r) for r in prefixes) :])
    paths = 0
    for arg in rest:
        if arg in _FLAGS:
            continue
        name, separator, value = arg.partition("=")
        if arg.startswith(_ATTACHED) and len(arg) > 2:
            name, value = arg[:2], arg[2:].removeprefix("=")
        elif name in _VALUED and not separator:
            value = next(rest, "")
        if name in _VALUED:
            if not value or (name == "-p" and not value.startswith("no:")):
                raise _ProceedError(f"{label}: argument {arg} is not allowed")
            continue
        path = PurePosixPath(arg.split("::", 1)[0])
        if arg.startswith("-") or path.is_absolute() or ".." in path.parts:
            raise _ProceedError(f"{label}: argument {arg} is not allowed")
        if not (worktree / path).exists():
            raise _ProceedError(f"{label}: the falsifier names a missing file {path}")
        paths += 1
    if not paths:
        raise _ProceedError(f"{label}: the command names no test file")
    return argv


def _run(
    label: str,
    command: str,
    argv: list[str],
    worktree: Path,
    report: Path,
    deadline: float,
    limit: float,
) -> ModelReadFirstReading:
    stopped = f"{label}: stopped at the time limit of {limit:g}s"
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _ProceedError(stopped)
    env = scrub_git_location_env()
    for name in _DROPPED_ENV:
        env.pop(name, None)
    env |= {
        "UV_FROZEN": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        # The scratch directory holds the plugin and nothing else to import.
        "PYTHONPATH": str(report.parent),
    }
    log = report.with_suffix(".log")
    with log.open("wb") as out:
        try:
            process = subprocess.Popen(
                [
                    *argv,
                    f"--junitxml={report}",
                    "-p",
                    "no:cacheprovider",
                    "-p",
                    _WATCH_PLUGIN,
                    f"--rsd-stand-in-root={worktree}",
                    f"--rsd-stand-in-file={report.with_suffix(_WATCH_SUFFIX)}",
                ],
                cwd=worktree,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            raise _ProceedError(
                f"{label}: the runner could not start ({type(exc).__name__})"
            ) from None
        try:
            code = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise _ProceedError(stopped) from None
        finally:
            # The whole group: `uv run` leaves pytest running when only its own process is stopped.
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    return ModelReadFirstReading(
        label=label,
        command=command,
        exit_code=code,
        output_tail="\n".join(lines[-_TAIL_LINES:])[-_TAIL_CHARS:],
    )


def _judge(reading: ModelReadFirstReading, report: Path) -> None:
    """Raise unless pytest's own report says tests ran, none was skipped and none failed."""
    label = reading.label
    if reading.exit_code == 5:
        raise _ProceedError(f"{label}: the falsifier selects no test")
    if reading.exit_code != 0:
        raise _ProceedError(
            f"{label}: exit {reading.exit_code} from `{reading.command}`"
        )
    try:
        suites = list(ET.parse(report).getroot().iter("testsuite"))
        tests, skipped, failures, errors = (
            sum(int(suite.get(name, "0")) for suite in suites)
            for name in ("tests", "skipped", "failures", "errors")
        )
    except (OSError, ET.ParseError, ValueError):
        raise _ProceedError(f"{label}: no test report was written") from None
    if tests == 0:
        raise _ProceedError(f"{label}: the falsifier selects no test")
    if skipped:
        raise _ProceedError(f"{label}: {skipped} selected test(s) were skipped")
    if failures or errors:
        raise _ProceedError(f"{label}: the test report holds a failure")


def _judge_stand_ins(label: str, report: Path) -> None:
    """Raise unless the watch was on and no test's own handler ran in place of a real one."""
    try:
        lines = (
            report.with_suffix(_WATCH_SUFFIX).read_text(encoding="utf-8").splitlines()
        )
    except (OSError, UnicodeError):
        lines = []
    if "armed" not in lines:
        raise _ProceedError(
            f"{label}: the stand-in watch did not load, so what the test ran is unread"
        )
    found = sorted(set(lines) - {"armed"})
    if found:
        raise _ProceedError(
            f"{label}: the test ran its own {', '.join(found[:3])} in place of a node handler; "
            "run the criterion through the real handler, and when it fails add that "
            "failing test and do the work"
        )


class HandlerRsdReadFirst:
    """NOTHING-CHANGED only when every named criterion's falsifier ran tests, all passed and none ran a stand-in."""

    def handle(self, request: ModelReadFirstRequest) -> ModelReadFirstResult:
        readings: list[ModelReadFirstReading] = []
        head = ""
        try:
            try:
                settings = load_read_first_settings()
            except Exception as exc:  # any settings failure is one fact: do the work
                raise _ProceedError(
                    f"the settings could not be read ({type(exc).__name__})"
                ) from None
            limit = settings.time_limit_seconds or 0.0
            deadline = time.monotonic() + limit
            worktree = Path(request.worktree).resolve()
            allowed = settings.allowed_runners or ()
            criteria = _quoted_criteria(request, allowed)
            head = _default_branch_head(worktree, deadline)
            # Every command is checked before any runs.
            runs = [
                (label, command, _argv(label, command, allowed, worktree))
                for label, written in criteria
                for command in (_as_run(text, allowed) for text in written)
            ]
            with tempfile.TemporaryDirectory(prefix="rsd-read-first-") as scratch:
                plugin = resources.files(_PACKAGE).joinpath(f"{_WATCH_PLUGIN}.py")
                Path(scratch, f"{_WATCH_PLUGIN}.py").write_bytes(plugin.read_bytes())
                for index, (label, command, argv) in enumerate(runs):
                    report = Path(scratch) / f"report-{index}.xml"
                    reading = _run(
                        label, command, argv, worktree, report, deadline, limit
                    )
                    readings.append(reading)
                    _judge(reading, report)
                    _judge_stand_ins(label, report)
            if _default_branch_head(worktree, deadline) != head:
                raise _ProceedError("the default branch head moved during the run")
        except _ProceedError as proceed:
            return ModelReadFirstResult(
                verdict=EnumReadFirstVerdict.PROCEED,
                ticket=request.ticket,
                head=head,
                reason=" ".join(str(proceed).split()),
                readings=tuple(readings),
            )
        return ModelReadFirstResult(
            verdict=EnumReadFirstVerdict.NOTHING_CHANGED,
            ticket=request.ticket,
            head=head,
            readings=tuple(readings),
        )
