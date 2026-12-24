# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run each criterion's falsifier on the default branch head, and read it as met only when a test ran and passed.

A run that executed a test's own handler in place of a node handler is not met either (``rsd_stand_in_watch``).
Every doubt answers PROCEED: the job then does its work as it would have. So does a pass that could not prove the
criterion: a line that places its test in another repository than the worktree's, and a command that selects a whole
file or folder that neither a merged contract of the ticket nor a merged commit naming it ties to the work. A command is never given to a shell; it is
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
from dataclasses import dataclass
from importlib import resources
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.contract_subject import (
    github_repository_from_remote,
)
from omnimarket.nodes.node_rsd_read_first_effect.models import (
    EnumReadFirstVerdict,
    ModelReadFirstReading,
    ModelReadFirstRequest,
    ModelReadFirstResult,
    ModelReadFirstSettings,
)
from omnimarket.occ_contract_pin import canonical_ac_label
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
# A branch of the remote, as prose writes it: "fails at origin/dev".
_REMOTE_BRANCH = re.compile(r"origin/[^\s:]+(?<!\.py)")
# A repository is recognised by its shape, never by a list of names; a dotted name or a path is not one.
_REPOSITORY = r"(?:omni|onex|knowledge)[\w-]*"
_NAMED = re.compile(
    rf"\b(?:in|of|from|against|at)\s+(?:omni[\w-]*-ai/)?({_REPOSITORY})(?![\w/-]|\.\w)"
    r"|(?<![\w-])([\w-]+)\s+(?:repository|repositories|repos?|clones?|worktrees?|checkouts?)(?![\w/-]|\.\w)",
    re.IGNORECASE,
)
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_WOULD_NOT_PROVE = "its pass would not prove the criterion"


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
    if _REMOTE_BRANCH.fullmatch(word):
        return False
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


def _broken_filter(rest: str) -> bool:
    """Whether the word straight after a filter's value reads as the rest of it: ``-k some_case other_case``."""
    word = next(iter(rest.split()), "").lstrip("\"'`*").rstrip("\"'`*.,;:)")
    return "_" in word and not re.fullmatch(_REPOSITORY, word, re.IGNORECASE)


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
        or (filtered and _broken_filter(rest))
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


@dataclass(frozen=True, slots=True)
class _Criterion:
    """One requested criterion as quoted, with the commands of its falsifier as written."""

    label: str
    text: str
    falsifier: str
    commands: tuple[str, ...]


def _quoted_criteria(
    request: ModelReadFirstRequest,
    runners: tuple[tuple[str, ...], ...],
) -> list[_Criterion]:
    """Each requested label with its quoted criterion and the commands of its falsifier."""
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
    found: list[_Criterion] = []
    for label in request.labels:
        matching = [u for u in units if (u.label or "").lower() == label.lower()]
        if len(matching) != 1:
            count = "no" if not matching else "more than one"
            raise _ProceedError(f"{label}: {count} quoted criterion line")
        falsifier = matching[0].falsifier or ""
        spans = _commands(label, falsifier, runners, Path(request.worktree))
        found.append(_Criterion(label, matching[0].text, falsifier, spans))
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


def _named_repositories(falsifier: str, commands: tuple[str, ...]) -> list[str]:
    """The repositories the prose around the commands names, in order; "this repository" names none."""
    prose = falsifier
    for command in commands:
        prose = prose.replace(command, " ", 1)
    prose = re.sub(r"[`*]|'s\b", "", _LINK.sub(r"\1", prose))
    names = (match.group(1) or match.group(2) for match in _NAMED.finditer(prose))
    return list(dict.fromkeys(name for name in names if name.lower() != "this"))


def _refuse_another_repository(
    criterion: _Criterion, worktree: Path, deadline: float
) -> None:
    """Raise when the line places its test anywhere but in the repository the worktree's ``origin`` names."""
    named = _named_repositories(criterion.falsifier, criterion.commands)
    if not named:
        return
    url = _git(worktree, deadline, "remote", "get-url", "origin")
    repository = github_repository_from_remote(url) if url else None
    own = repository.split("/")[-1] if repository else ""
    for name in named:
        if name.lower().replace("-", "_") != own.lower().replace("-", "_"):
            raise _ProceedError(
                f"{criterion.label}: the falsifier places its test in '{name}', not shown to be this "
                f"worktree's repository, so {_WOULD_NOT_PROVE}"
            )


def _whole_paths(command: str, runners: tuple[tuple[str, ...], ...]) -> tuple[str, ...]:
    """The paths of a command that selects a whole file or folder: no ``-k``, and a path without ``::``."""
    end = _runner_end(command, runners)
    words = iter(shlex.split(command[end:])) if end is not None else iter(())
    paths: list[str] = []
    for word in words:
        if word.startswith("-k"):
            return ()
        if word in _VALUED:
            next(words, None)
        elif not word.startswith("-"):
            paths.append(word)
    if all("::" in path for path in paths):
        return ()
    return tuple(path.split("::", 1)[0] for path in paths)


def _criterion_words(text: str, label: str) -> str:
    """A criterion's words before its falsifier, without label, white space, link marks, backticks and bold marks."""
    cut = max(
        text.lower().rfind(marker)
        for marker in DEFAULT_CRITERION_POLICY.falsifier_markers
    )
    words = text[:cut] if cut >= 0 else text
    words = "".join(re.sub(r"`|\*\*|__", "", _LINK.sub(r"\1", words)).split())
    words = re.sub(rf"^{re.escape(label)}(?!\d)", "", words, flags=re.IGNORECASE)
    return words.strip(":-\u2013\u2014.;,(")


def _contract_binds(document: str, criterion: _Criterion) -> bool:
    """Whether a contract binds the label, live, and holds the quoted criterion's words for it."""
    wanted = canonical_ac_label(criterion.label)
    try:
        contract = yaml.safe_load(document)
        items = [i for i in contract["dod_evidence"] if isinstance(i, dict)]
        retired = resolve_retirements(items).pairs
        bound = any(
            canonical_ac_label(str(raw)) == wanted
            and (item["id"], wanted) not in retired
            for item in items
            for raw in item.get("binds_ac") or ()
        )
        held = [
            entry if isinstance(entry, str) else str(entry["statement"])
            for requirement in contract["requirements"]
            for entry in requirement["acceptance"]
            if canonical_ac_label(entry if isinstance(entry, str) else str(entry["id"]))
            == wanted
        ]
    except (yaml.YAMLError, AttributeError, KeyError, TypeError, ValueError):
        return False
    words = _criterion_words(criterion.text, criterion.label)
    return bool(wanted and words and bound and held) and all(
        _criterion_words(one, criterion.label) == words for one in held
    )


def _ticket_changed(
    ticket: str, paths: tuple[str, ...], worktree: Path, deadline: float
) -> bool:
    """Whether a commit of this head that names the ticket as a whole word changed a file the paths select."""
    if not re.fullmatch(r"[A-Za-z]+-\d+", ticket):
        return False
    log = _git(
        worktree,
        deadline,
        "-c",
        "core.quotePath=false",
        "log",
        "--extended-regexp",
        f"--grep=(^|[^A-Za-z0-9_]){ticket}($|[^A-Za-z0-9_])",
        "--diff-merges=off",
        "--diff-filter=d",
        "--name-only",
        "--relative",
        "--format=",
        "HEAD",
    )
    changed = (log or "").splitlines()
    for path in paths:
        selected = PurePosixPath(path).as_posix()
        if not (worktree / path).is_dir():
            if selected in changed:
                return True
            continue
        folder = "" if selected == "." else f"{selected}/"
        # A folder selects its test modules, not every file it holds.
        for name in changed:
            file = PurePosixPath(name).name
            tested = file.startswith("test_") or file.endswith("_test.py")
            if name.startswith(folder) and file.endswith(".py") and tested:
                return True
    return False


def _refuse_unproven(
    ticket: str,
    criterion: _Criterion,
    runners: tuple[tuple[str, ...], ...],
    worktree: Path,
    deadline: float,
) -> None:
    """Raise when a command selects a whole file or folder and nothing merged ties its pass to the criterion."""
    whole = [
        (command, paths)
        for command in criterion.commands
        if (paths := _whole_paths(command, runners))
    ]
    if not whole:
        return
    document = _git(worktree, deadline, "show", f"HEAD:contracts/{ticket}.yaml")
    if document is not None and _contract_binds(document, criterion):
        return
    for command, paths in whole:
        if not _ticket_changed(ticket, paths, worktree, deadline):
            raise _ProceedError(
                f"{criterion.label}: `{command}` selects a whole file or folder that no merged contract "
                f"or commit of {ticket} ties to it, so {_WOULD_NOT_PROVE}"
            )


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
            runs = []
            for criterion in criteria:
                _refuse_another_repository(criterion, worktree, deadline)
                runs += [
                    (
                        criterion.label,
                        command,
                        _argv(criterion.label, command, allowed, worktree),
                    )
                    for command in (_as_run(c, allowed) for c in criterion.commands)
                ]
                _refuse_unproven(request.ticket, criterion, allowed, worktree, deadline)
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
