# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read on a lab host: the lane runs alive there, and what each named run with no process left (OMN-26673).

Sent to the host's ``python3`` on standard input, so it imports the standard library only and changes nothing. Its one
argument is JSON: ``runs`` (run ids to explain), ``runs_dir`` (where the runner keeps a run's context), ``transcripts_dir``,
``roots`` (the registry roots whose worktrees a lane may hold) and ``git_timeout_s``. It prints one JSON document: ``live`` and ``evidence``.
"""

from __future__ import annotations

import glob
import json
import os
import re
import signal
import subprocess
import sys
from datetime import UTC, datetime

# A live run is its supervisor (the runner, by its --run-id) or its engine (the run script in the run's context).
_LIVE = re.compile(
    r"onex_remote_lane\.py\S* run .*--run-id (rlane-[\w-]+)|/(rlane-[\w-]+)\.ctx/run\.sh"
)
_OUTCOME = re.compile(r"^LANE_RESULT outcome=([\w-]+)", re.MULTILINE)
_DELEGATION = re.compile(
    r"^DELEGATION (delegated=\d+(?: (?:runs|codex|jev|lab|glm|delegation_reason)=\S+)*)",
    re.MULTILINE,
)
_LEFT = re.compile(r"^(?:BLOCKER|LEFT): (.+)$", re.MULTILINE)
_PULL = re.compile(r"github\.com/[\w.-]+/([\w.-]+)/pull/(\d+)")
_GUARD_END = re.compile(r"^LANE-GUARD-END (\{.*\})$", re.MULTILINE)
_TAIL_BYTES = 400_000


def _text(path: str, tail: int = 0) -> str:
    try:
        with open(path, "rb") as handle:
            if tail:
                handle.seek(max(0, os.path.getsize(path) - tail))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def _git(limit: int, tree: str, *args: str) -> str:
    try:
        done = subprocess.run(
            ["git", "-C", tree, *args],
            capture_output=True,
            text=True,
            timeout=limit,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def live_runs() -> list[str]:
    listing = subprocess.run(
        ["ps", "-ww", "-eo", "args="], capture_output=True, text=True, check=True
    ).stdout
    found = {
        match.group(1) or match.group(2)
        for line in listing.splitlines()
        if (match := _LIVE.search(line))
    }
    return sorted(found)


def _transcript(run: str, transcripts: str) -> dict[str, object]:
    """The last thing the lane said, whether it ended its own turn, when, and the pull request it opened."""
    files = glob.glob(f"{transcripts}/*{run}*/*.jsonl")
    if not files:
        return {}
    said, stop, at = "", "", ""
    creates: set[str] = set()
    pulls: set[str] = set()
    for line in _text(max(files, key=os.path.getmtime)).splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        at = entry.get("timestamp") or at
        message = entry.get("message") or {}
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            kind = part.get("type")
            if kind == "tool_use" and "pr-create" in json.dumps(part.get("input")):
                creates.add(str(part.get("id")))
            elif kind == "tool_result" and part.get("tool_use_id") in creates:
                pulls |= {
                    "#".join(p) for p in _PULL.findall(json.dumps(part.get("content")))
                }
            elif kind == "text" and entry.get("type") == "assistant":
                said = str(part.get("text", ""))
        if entry.get("type") == "assistant":
            stop = str(message.get("stop_reason") or "")
    return {"said": said if stop == "end_turn" else "", "at": at, "pulls": pulls}


def _signal(guard: dict[str, object], code: int | None) -> str:
    if guard.get("oom_kills"):
        return "SIGKILL (out of memory)"
    named = str(guard.get("stopped_by_signal") or guard.get("signal") or "")
    if named and not named.isdigit():
        return named
    number = int(named) if named else (code or 0) - 128
    try:
        return signal.Signals(number).name
    except ValueError:
        return ""


def _work(run: str, runs_dir: str, roots: list[str], limit: int) -> dict[str, object]:
    """The lane's worktree with its branch; a tree on a branch wins over a detached one."""
    lane = run.removeprefix("rlane-").rsplit("-", 1)[0]
    trees = [
        (os.path.relpath(tree, root), tree)
        for root in roots
        for tree in sorted(glob.glob(f"{root}/omni_worktrees/{lane}/*"))
    ]
    trees.append((f"{os.path.basename(runs_dir)}/{run}", f"{runs_dir}/{run}"))
    for name, tree in trees:
        branch = (
            _git(limit, tree, "symbolic-ref", "--short", "-q", "HEAD")
            if os.path.exists(f"{tree}/.git")
            else ""
        )
        if branch:
            head = _git(limit, tree, "rev-parse", "HEAD")
            held = _git(limit, tree, "rev-parse", "-q", "--verify", f"origin/{branch}")
            return {
                "worktree": name,
                "branch": branch,
                "pushed": bool(head) and held == head,
            }
    return {}


def evidence(
    run: str, runs_dir: str, transcripts: str, roots: list[str], limit: int
) -> dict[str, object]:
    ctx = f"{runs_dir}/{run}.ctx"
    out = _text(f"{ctx}/run.out", _TAIL_BYTES)
    code_text = _text(f"{ctx}/run.rc").strip()
    code = int(code_text) if code_text.isdigit() else None
    ends = _GUARD_END.findall(out)
    try:
        guard = json.loads(ends[-1]) if ends else {}
    except ValueError:
        guard = {}
    talk = _transcript(run, transcripts)
    said = str(talk.get("said", ""))
    outcomes, left = _OUTCOME.findall(said), _LEFT.findall(said)
    delegations = _DELEGATION.findall(said)
    opened = talk.get("pulls")
    pulls = sorted(opened) if isinstance(opened, set) else []
    found: dict[str, object] = {
        "run": run,
        "started": bool(talk) or os.path.exists(f"{ctx}/run.pid"),
        # A turn the lane ended itself with no outcome line is an unknown result, not a death.
        "outcome": outcomes[-1] if outcomes else "unknown" if said else "",
        "exit_code": code,
        "delegation": delegations[-1] if delegations else "",
        "pr": pulls[0] if len(pulls) == 1 else "",
        "note": left[-1][:600] if left else "",
        **_work(run, runs_dir, roots, limit),
    }
    if not said:
        found["signal"] = _signal(guard, code)
    if talk.get("at"):
        found["ended_at"] = talk["at"]
    elif code is not None:
        found["ended_at"] = datetime.fromtimestamp(
            os.path.getmtime(f"{ctx}/run.rc"), UTC
        ).isoformat()
    return found


def main() -> None:
    request = json.loads(sys.argv[1])
    runs_dir = os.path.expandvars(request["runs_dir"])
    transcripts = os.path.expandvars(request["transcripts_dir"])
    roots = [os.path.expandvars(root) for root in request["roots"]]
    limit = int(request["git_timeout_s"])
    live = live_runs()
    ended = [run for run in request["runs"] if run not in live]
    answer = {
        "live": live,
        "evidence": [
            evidence(run, runs_dir, transcripts, roots, limit) for run in ended
        ],
    }
    sys.stdout.write(json.dumps(answer) + "\n")


if __name__ == "__main__":
    main()
