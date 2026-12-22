# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Name every cleanup unit that is dead, in each of four ways (OMN-26097).

On a lab host a hand-placed drop-in (``90-hold-31d9.conf``, ``ConditionPathExists`` on a path
that never exists) kept onex-worktree-triage from running for 21 days. Four other cleaners failed
unseen: one ExecStart ``--project`` path no longer existed, one unit failed every run, one sat
activating for 3 days. Root read 89 percent and nothing paged, because the alarms read free space
above its floor.

A cleanup unit is dead when

* it has a drop-in with a ``Condition*`` line and the drop-in file is older than 48 hours,
* an ExecStart ``path=`` or ``--project`` value does not exist,
* its last three runs (one entry per distinct InvocationID) did not succeed, or
* it has been activating longer than its start timeout (an infinite timeout counts as 6 hours).

The check reads ``systemctl list-unit-files``, ``show`` and ``cat`` output and the drop-in file's
mtime. It changes no unit. The only write is the run history, in the caller's own state file.
A timestamp is read in the zone ``systemctl`` printed it in: ``UTC`` when it says so, else the host's local time (OMN-28162).
"""

from __future__ import annotations

import fnmatch
import json
import re
import subprocess
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path

STALE_CONDITION_DROPIN = "stale-condition-dropin"
EXECSTART_PATH_MISSING = "execstart-path-missing"
FAILED_LAST_3 = "failed-last-3"
ACTIVATING_TOO_LONG = "activating-past-timeout"

DROPIN_MAX_AGE_S = 48 * 3600
INFINITE_TIMEOUT_CAP_S = 6 * 3600
FAILED_RUNS = 3
HISTORY_KEEP = 10
CLEANUP_UNIT_PATTERNS = (
    "onex-*retention*",
    "onex-*worktree*",
    "onex-*disk*",
    "onex-*tmp*",
    "onex-*reaper*",
    "onex-*gc*",
    "onex-*cleanup*",
    "onex-*triage*",
    "onex-*prune*",
)

Runner = Callable[..., subprocess.CompletedProcess[str]]

_UNIT_S = {
    "us": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "min": 60.0,
    "h": 3600.0,
    "d": 86400.0,
    "w": 604800.0,
}
_PATH = re.compile(r"\bpath=([^\s;]+)")
# The value may be quoted inside a ``bash -c`` command line; the quotes are not part of the path (OMN-28162).
_PROJECT = re.compile(r"""--project[ =]["']?([^\s;"']+)""")
_STAMP = re.compile(r"^\s*(?:\w{3}\s+)?(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\s+(\S+))?")


def _seconds(text: str) -> float | None:
    """A systemd timespan (``1min 30s``) in seconds; None for infinity or garbage."""
    parts = re.findall(r"(\d+(?:\.\d+)?)(us|ms|min|s|h|d|w)", text)
    if not parts or "infinity" in text:
        return None
    return sum(float(n) * _UNIT_S[u] for n, u in parts)


def _stamp(text: str) -> datetime | None:
    found = _STAMP.match(text)
    if not found:
        return None
    printed = datetime.strptime(found.group(1), "%Y-%m-%d %H:%M:%S")
    # A naive time's astimezone() reads it as this process's local time, the zone systemctl printed it in.
    return (
        printed.replace(tzinfo=UTC)
        if found.group(2) == "UTC"
        else printed.astimezone(UTC)
    )


def _dropins(cat: str) -> list[tuple[str, str]]:
    """(path, body) for every drop-in section of ``systemctl cat`` output."""
    sections: list[tuple[str, list[str]]] = []
    for line in cat.splitlines():
        if line.startswith("# /"):
            sections.append((line[2:].strip(), []))
        elif sections:
            sections[-1][1].append(line)
    return [(p, "\n".join(b)) for p, b in sections if ".d/" in p]


def classify_unit(
    name: str,
    show: dict[str, str],
    cat: str,
    *,
    now: datetime,
    exists: Callable[[str], bool],
    mtime: Callable[[str], float | None],
    recent_results: Sequence[str],
) -> tuple[str, ...]:
    """The reasons a unit is dead, in a fixed order; () for a healthy unit."""
    reasons: list[str] = []
    for path, body in _dropins(cat):
        if not any(line.strip().startswith("Condition") for line in body.splitlines()):
            continue
        stamp = mtime(path)
        if stamp is not None and now.timestamp() - stamp > DROPIN_MAX_AGE_S:
            reasons.append(STALE_CONDITION_DROPIN)
            break
    exec_start = show.get("ExecStart", "")
    if any(
        not exists(p)
        for p in [*_PATH.findall(exec_start), *_PROJECT.findall(exec_start)]
    ):
        reasons.append(EXECSTART_PATH_MISSING)
    last = list(recent_results)[-FAILED_RUNS:]
    if len(last) == FAILED_RUNS and all(result != "success" for result in last):
        reasons.append(FAILED_LAST_3)
    if show.get("ActiveState") == "activating":
        since = _stamp(show.get("StateChangeTimestamp", ""))
        limit = _seconds(show.get("TimeoutStartUSec", ""))
        limit = INFINITE_TIMEOUT_CAP_S if limit is None else limit
        if since is not None and (now - since).total_seconds() > limit:
            reasons.append(ACTIVATING_TOO_LONG)
    return tuple(reasons)


def _run(
    argv: Sequence[str], *, wait_s: int = 60, **_: object
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            list(argv),
            capture_output=True,
            text=True,
            check=False,
            timeout=wait_s,
        )
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(list(argv), 124, "", f"timed out: {exc}")
    except OSError as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", str(exc))


def _mtime(path: str) -> float | None:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def _load(history_path: Path | None) -> dict[str, list[list[str]]]:
    if history_path is None:
        return {}
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def check_cleanup_units(
    *,
    run: Runner | None = None,
    now: datetime | None = None,
    exists: Callable[[str], bool] | None = None,
    mtime: Callable[[str], float | None] | None = None,
    history_path: Path | None = None,
    record_history: bool = False,
    user: bool = False,
    patterns: Sequence[str] = CLEANUP_UNIT_PATTERNS,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Every dead cleanup service of one systemd scope, as (unit, reasons), sorted by name.

    A scope systemctl cannot read (no systemd, no user bus) yields (). The run history is read
    from history_path and written back only when record_history is true.
    """
    runner = run or _run
    moment = now or datetime.now(UTC)
    present = exists or (lambda path: Path(path).exists())
    scope = ["--user"] if user else []
    listed = runner(
        [
            "systemctl",
            "list-unit-files",
            *scope,
            "--type=service",
            "--no-legend",
            "--plain",
        ]
    )
    if listed.returncode != 0:
        return ()
    names = sorted(
        {
            line.split()[0]
            for line in listed.stdout.splitlines()
            if line.split()
            and any(fnmatch.fnmatch(line.split()[0], p) for p in patterns)
        }
    )
    history = _load(history_path)
    dead: list[tuple[str, tuple[str, ...]]] = []
    for name in names:
        shown = runner(["systemctl", "show", *scope, "--no-pager", name])
        if shown.returncode != 0:
            continue
        show = dict(
            line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line
        )
        cat = runner(["systemctl", "cat", *scope, "--no-pager", name]).stdout
        runs = history.get(name, [])
        invocation = show.get("InvocationID", "")
        if (
            invocation
            and show.get("ActiveState") in {"inactive", "failed"}
            and (not runs or runs[-1][0] != invocation)
        ):
            runs = [*runs, [invocation, show.get("Result", "")]][-HISTORY_KEEP:]
        history[name] = runs
        reasons = classify_unit(
            name,
            show,
            cat,
            now=moment,
            exists=present,
            mtime=mtime or _mtime,
            recent_results=[result for _, result in runs],
        )
        if reasons:
            dead.append((name, reasons))
    if record_history and history_path is not None:
        history_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = history_path.with_name(history_path.name + ".tmp")
        temporary.write_text(
            json.dumps(history, sort_keys=True) + "\n", encoding="utf-8"
        )
        temporary.replace(history_path)
    return tuple(dead)


def last_good_runs(
    *,
    run: Runner | None = None,
    user: bool = False,
    patterns: Sequence[str] = CLEANUP_UNIT_PATTERNS,
    exclude: Sequence[str] = (),
) -> tuple[tuple[str, datetime | None], ...]:
    """Every cleanup service of one scope with the end of its last run when that run succeeded, else None.

    A unit that is running, has never run or failed its last run reads None; the caller keeps the good run it saw
    before. A scope systemctl cannot read yields () (OMN-28174).
    """
    runner = run or _run
    scope = ["--user"] if user else []
    listed = runner(
        [
            "systemctl",
            "list-unit-files",
            *scope,
            "--type=service",
            "--no-legend",
            "--plain",
        ]
    )
    if listed.returncode != 0:
        return ()
    names = sorted(
        {
            line.split()[0]
            for line in listed.stdout.splitlines()
            if line.split()
            and line.split()[0] not in exclude
            and any(fnmatch.fnmatch(line.split()[0], p) for p in patterns)
        }
    )
    runs: list[tuple[str, datetime | None]] = []
    for name in names:
        shown = runner(["systemctl", "show", *scope, "--no-pager", name])
        show = dict(
            line.split("=", 1) for line in shown.stdout.splitlines() if "=" in line
        )
        good = shown.returncode == 0 and show.get("Result") == "success"
        ended = _stamp(show.get("ExecMainExitTimestamp", "")) if good else None
        runs.append((name, ended))
    return tuple(runs)


def alarm_lines(dead: Sequence[tuple[str, Sequence[str]]]) -> tuple[str, ...]:
    """One alarm line per dead unit, for the status line and the disk alarm."""
    return tuple(f"cleanup unit dead: {name} ({', '.join(why)})" for name, why in dead)


def status_line(dead: Sequence[tuple[str, Sequence[str]]]) -> str:
    """The status line: every dead unit by name with its reasons, or that none is dead."""
    if not dead:
        return "cleanup units: none dead"
    return "cleanup units dead: " + "; ".join(f"{n} ({', '.join(w)})" for n, w in dead)
