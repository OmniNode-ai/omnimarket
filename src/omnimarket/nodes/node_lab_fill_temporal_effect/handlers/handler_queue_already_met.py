# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a queue line's criteria already pass, read before its model job is sent (OMN-28209).

The reading is ``node_rsd_read_first_effect``'s, run through the command the RSD version settings hold in ``v2_steps``
and placed as a lab work unit with no model, at the default-branch head of the line's repository. It runs for a code line
of version 2 with no pull request of its own (version 1.1 and control are the comparison and are sent as before). This
module parses and runs no criterion: it passes the brief's quoted lines to that command and reads its verdict line.
Every doubt answers PROCEED, so the job is placed as it would have been.
"""

from __future__ import annotations

import re
import shlex
import subprocess
from collections.abc import Callable, Sequence
from itertools import takewhile
from pathlib import Path

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.handlers.rsd_version import decide_rsd_version
from omnimarket.models.rsd_version.model_rsd_version import (
    ModelRsdSettings,
    ModelRsdVersionRequest,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    delivers_of,
    is_read_only,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_already_met import (
    EnumAlreadyMet,
    ModelAlreadyMetRequest,
    ModelAlreadyMetResult,
    ModelAlreadyMetSettings,
)

SETTINGS_DOCUMENT = "lane_queue_read_first"
_COMMAND_MARK = "node_rsd_read_first_effect"
_VERDICT = "RSD-READ-FIRST NOTHING-CHANGED"
_PLACEHOLDERS = {
    "<file holding the quoted ticket-criteria lines>": "{criteria_file}",
    "<worktree>": "{worktree}",
}
_ROW_READINGS = 1800

#: What the lab unit runs, with the standard library alone. Its worktree is a detached tree of a bare cache that has no
#: ``origin/HEAD``, which the command checks, so it points that ref at the sha the unit was sent. It prints each reading
#: with the last lines of its output, and the command's verdict line last so a cut log tail keeps it.
UNIT_SCRIPT = """
import os, subprocess, sys, tempfile
criteria, limit, words = sys.argv[1], float(sys.argv[2]), sys.argv[3:]
subprocess.run(["git", "update-ref", "--no-deref", "refs/remotes/origin/HEAD", "HEAD"], check=True)
with tempfile.TemporaryDirectory() as scratch:
    path = os.path.join(scratch, "criteria.txt")
    with open(path, "w", encoding="utf-8") as out:
        out.write(criteria)
    argv = [os.path.expandvars(w).replace("{criteria_file}", path).replace("{worktree}", os.getcwd()) for w in words]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=limit)
lines = done.stdout.splitlines()
tail = []
for line in lines[1:] + [""]:
    if line.startswith("  | "):
        tail.append(line[4:])
        continue
    for kept in tail[-3:]:
        print("  | " + kept[-200:])
    tail = []
    if line.startswith("criterion="):
        print(line[:400])
print(done.stderr[-500:], file=sys.stderr)
print(lines[0] if lines else "")
sys.exit(done.returncode)
"""

#: The default-branch head of a repository, or None when it cannot be read.
HeadReader = Callable[[str], str | None]
#: Runs one lab-work command line within a time limit: its exit code and stdout, or None when the limit ended it.
UnitRunner = Callable[[Sequence[str], int], tuple[int, str] | None]


def clone_head(registry_root: str, repo: str, limit_seconds: int) -> str | None:
    """``origin/HEAD`` of the host's clone of ``repo``, which the clone sync keeps current."""
    clone = Path(registry_root) / repo.rsplit("/", 1)[-1]
    try:
        done = subprocess.run(
            ["git", "-C", str(clone), "rev-parse", "refs/remotes/origin/HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=limit_seconds,
            env=scrub_git_location_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _unread_head(repo: str) -> str | None:
    return None


def run_unit(argv: Sequence[str], limit_seconds: int) -> tuple[int, str] | None:
    try:
        done = subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=limit_seconds,
        )
    except subprocess.TimeoutExpired:
        return None
    return done.returncode, done.stdout


def _command_words(v2_steps: str, ticket: str, labels: str) -> list[str] | None:
    """The settings' read-first command as words, or None when the text holds none this step can fill."""
    spans = [s for s in re.findall(r"`([^`]+)`", v2_steps) if _COMMAND_MARK in s]
    if len(spans) != 1:
        return None
    text = spans[0].replace("<ticket>", ticket).replace("<AC1,AC2>", labels)
    for placeholder, filled in _PLACEHOLDERS.items():
        text = text.replace(placeholder, filled)
    if re.search(r"<[^<>]*>", text):
        return None
    try:
        return shlex.split(text)
    except ValueError:
        return None


def _quoted_block(ticket: str, brief: str) -> str:
    lines = [line.strip() for line in brief.splitlines()]
    head = f"ticket-criteria: {ticket}"
    if head not in lines:
        return ""
    quoted = takewhile(
        lambda line: line.startswith(">"), lines[lines.index(head) + 1 :]
    )
    block = "\n".join(quoted)
    return f"{head}\n{block}\n" if block else ""


class HandlerQueueAlreadyMet:
    """NOTHING-CHANGED only when the lab unit's command said so for this ticket at this head."""

    def __init__(
        self,
        *,
        settings: ModelAlreadyMetSettings | None = None,
        rsd: ModelRsdSettings | None = None,
        command: Sequence[str] = (),
        head_of: HeadReader = _unread_head,
        run: UnitRunner = run_unit,
    ) -> None:
        # The runtime builds a routed handler with no arguments; that one has no reading host, so it answers PROCEED.
        self._settings = settings or ModelAlreadyMetSettings()
        self._rsd = rsd
        self._command = command
        self._head_of = head_of
        self._run = run

    @property
    def time_limit_seconds(self) -> int:
        return self._settings.time_limit_seconds

    def handle(self, request: ModelAlreadyMetRequest) -> ModelAlreadyMetResult:
        try:
            return self._read(request)
        except Exception as exc:
            # A reading that fails for any reason places the job as before.
            return _proceed(f"the reading failed ({type(exc).__name__})")

    def _read(self, request: ModelAlreadyMetRequest) -> ModelAlreadyMetResult:
        if not self._settings.host:
            return _proceed("the step is off: no reading host is set")
        if request.pr != "-" or is_read_only(request.brief):
            return _proceed("not a new code line")
        if not re.fullmatch(r"OMN-\d+", request.ticket):
            return _proceed("no ticket to read")
        if self._rsd is None:
            return _proceed("no RSD settings are given")
        version = decide_rsd_version(
            ModelRsdVersionRequest(ticket=request.ticket, settings=self._rsd)
        ).version
        if version != self._rsd.version_names.v2:
            return _proceed(f"rsd-version {version} is sent as before")
        labels = ",".join(delivers_of(request.brief))
        criteria = _quoted_block(request.ticket, request.brief)
        if not labels or not criteria:
            return _proceed("the brief quotes no delivered criterion")
        words = _command_words(self._rsd.v2_steps, request.ticket, labels)
        if words is None:
            return _proceed("the RSD settings hold no read-first command")
        head = self._head_of(request.repo)
        if not head:
            return _proceed("the default-branch head could not be read")
        limit = self._settings.time_limit_seconds
        repo = request.repo if "/" in request.repo else f"OmniNode-ai/{request.repo}"
        argv = [
            *self._command,
            *("--repo", repo, "--sha", head, "--lane", request.lane),
            *("--kind", "test", "--host", self._settings.host),
            *("--timeout", str(limit), "--need", "uv", "--"),
            *("env", "PYTHONDONTWRITEBYTECODE=1", "python3", "-c", UNIT_SCRIPT),
            *(criteria, str(limit), *words),
        ]
        answer = self._run(argv, limit)
        if answer is None:
            return _proceed(f"stopped at the time limit of {limit}s")
        code, output = answer
        said = [line for line in output.splitlines() if line.strip()]
        if code != 0 or not said:
            return _proceed(f"the command did not run: exit {code}")
        verdict = said[-1].split()
        if verdict != [*_VERDICT.split(), f"ticket={request.ticket}", f"head={head}"]:
            return _proceed(" ".join(verdict)[:300])
        readings = said[:-1]
        exits = [re.search(r" exit=(-?\d+) ", line) for line in readings]
        codes = [found[1] for found in exits if found]
        if not codes or any(each != "0" for each in codes):
            return _proceed("the verdict carries no passing reading")
        return ModelAlreadyMetResult(
            verdict=EnumAlreadyMet.NOTHING_CHANGED,
            head=head,
            rsd_version=version,
            readings=_one_cell(readings),
        )


def _proceed(reason: str) -> ModelAlreadyMetResult:
    return ModelAlreadyMetResult(verdict=EnumAlreadyMet.PROCEED, reason=reason)


def _one_cell(lines: Sequence[str]) -> str:
    """The readings as one ledger cell: each command line whole, its output tail sharing what room is left."""
    commands = sum(1 for line in lines if line.startswith("criterion="))
    room = max(_ROW_READINGS // max(commands, 1), 200)
    groups: list[list[str]] = []
    for line in lines:
        if line.startswith("criterion="):
            groups.append([line.strip()])
        elif groups:
            groups[-1].append(line.strip().removeprefix("| "))
    cells = []
    for command, *tail in groups:
        said = " / ".join(tail)[-max(room - len(command), 80) :]
        cells.append(f"{command} tail: {said}")
    return " ".join("; ".join(cells).replace("|", "/").split())


__all__ = [
    "SETTINGS_DOCUMENT",
    "UNIT_SCRIPT",
    "HandlerQueueAlreadyMet",
    "clone_head",
    "run_unit",
]
