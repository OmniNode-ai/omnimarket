# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A queue line whose pull request is merged or closed can never place (OMN-27594).

The remote-lane runner starts a line that continues a pull request only from the request's head branch. A merged or
closed request has deleted its branch, so the runner answers exit 70 ``pr-head-unreadable`` and the line came back
counted until its fourth attempt: 18 of the 102 lines leased between 18:04Z and 21:10Z on 2026-12-15, each taking one of
a run's six slots. Whether a request is merged or closed is a fact the plan step can read before it leases anything:
from the PR watcher's state where the host has it, and for a merge from the squash commit the registry's own clone of
the repository carries (``... (#7912)``). It never asks GitHub.

Only the request a line continues counts: the pull request cell and the brief's ``continues-pr=``. A request the brief
cites or supersedes is context, and may well be closed.

A request that neither source knows is not gone: an unknown answer keeps the line.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

MERGED = "merged"
CLOSED = "closed"
#: A line closed as done because its request merged carries a reason with this prefix, so no later plan reopens it as a
#: lane that never started.
MERGED_REASON_PREFIX = "pr-merged:"
_PR = re.compile(r"^([A-Za-z][\w.-]*)#(\d+)$")
_CONTINUES = re.compile(r"continues-pr=([A-Za-z][\w.-]*#\d+)")
_SQUASH_SUBJECT = re.compile(r"\(#(\d+)\)\s*$")


class ModelGonePr(BaseModel):
    """A pull request a line continues that is merged or closed, and where that was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pr: str
    state: Literal["merged", "closed"]
    source: str

    @property
    def reason(self) -> str:
        if self.state == MERGED:
            return f"{MERGED_REASON_PREFIX} {self.pr} merged ({self.source})"
        return f"stale: {self.pr} closed ({self.source})"


#: Answers the fact about one ``repo#number``; None when the source does not know the request or knows it open.
GonePrReader = Callable[[str], ModelGonePr | None]


def named_prs(pr_cell: str, brief: str) -> tuple[str, ...]:
    """The requests a line continues, the cell first. ``-`` is no request."""
    named = [pr_cell] if _PR.match(pr_cell) else []
    named += _CONTINUES.findall(brief)
    return tuple(dict.fromkeys(named))


#: The marks of a fenced example, which no reader of a brief takes for the brief's own words.
FENCES = ("```", "~~~")


def unfenced(brief: str) -> str:
    """The brief without its fenced examples."""
    kept: list[str] = []
    fence: str | None = None
    for line in brief.splitlines():
        marker = line.strip()[:3]
        if marker in FENCES:
            fence = None if fence == marker else marker if fence is None else fence
        elif fence is None:
            kept.append(line)
    return "\n".join(kept)


#: The brief cell of a second lane, which accepts a change another lane wrote. Only a whole line of its own declares it,
#: so a brief that quotes the cell in a sentence declares nothing (OMN-24049).
_SECOND_LANE = re.compile(r"(?m)^[ \t]*second-lane-pr=([\w.-]+#\d+)[ \t]*$")


def second_lane_prs(brief: str) -> tuple[str, ...]:
    """The pull requests a brief declares itself the second lane for. A fenced example declares none."""
    return tuple(dict.fromkeys(_SECOND_LANE.findall(unfenced(brief))))


def first_gone(prs: Sequence[str], reader: GonePrReader) -> ModelGonePr | None:
    for pr in prs:
        gone = reader(pr)
        if gone is not None:
            return gone
    return None


def watcher_reader(state_file: Path) -> GonePrReader:
    """Read the PR watcher's state file once, on the first question. A file that is absent or not a state reads as no
    answer for every request."""
    loaded: dict[str, Any] | None = None

    def read() -> dict[str, Any]:
        nonlocal loaded
        if loaded is None:
            try:
                document = json.loads(state_file.read_text(encoding="utf-8"))
                prs = document["prs"]
                loaded = {"prs": prs, "tick": str(document.get("last_tick", ""))}
            except (OSError, ValueError, KeyError, TypeError):
                loaded = {"prs": {}, "tick": ""}
        return loaded

    def ask(pr: str) -> ModelGonePr | None:
        state = read()
        try:
            fact = str(state["prs"][pr]["facts"]["state"]).lower()
        except (KeyError, TypeError):
            return None
        if fact not in (MERGED, CLOSED):
            return None
        return ModelGonePr(
            pr=pr, state=fact, source=f"PR watcher state {state['tick']}".strip()
        )

    return ask


def clone_reader(
    clone_root: Path,
    refs: Sequence[str],
    *,
    log_limit: int,
    timeout_seconds: int,
) -> GonePrReader:
    """A merge, read from the squash commit subjects (``... (#N)``) on the base branches of the repository's clone under
    ``clone_root``. A repository with no clone, or a ref the clone lacks, reads as no answer. A closed request leaves no
    commit, so this source never answers closed."""
    merged: dict[str, tuple[frozenset[int], str]] = {}

    def numbers(repo: str) -> tuple[frozenset[int], str]:
        if repo not in merged:
            found: set[int] = set()
            where = ""
            clone = clone_root / repo
            for ref in refs if clone.is_dir() else ():
                try:
                    done = subprocess.run(
                        [
                            "git",
                            "-C",
                            str(clone),
                            "log",
                            "--format=%s",
                            "-n",
                            str(log_limit),
                            ref,
                        ],
                        capture_output=True,
                        text=True,
                        timeout=timeout_seconds,
                        check=False,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if done.returncode != 0:
                    continue
                where = f"canonical clone {repo}"
                found.update(
                    int(match.group(1))
                    for subject in done.stdout.splitlines()
                    if (match := _SQUASH_SUBJECT.search(subject))
                )
            merged[repo] = (frozenset(found), where)
        return merged[repo]

    def ask(pr: str) -> ModelGonePr | None:
        match = _PR.match(pr)
        if match is None:
            return None
        found, where = numbers(match.group(1))
        if int(match.group(2)) not in found:
            return None
        return ModelGonePr(pr=pr, state=MERGED, source=where)

    return ask


#: Answers whether one ``repo#number`` is open and a draft; False when the watcher does not know it.
DraftPrReader = Callable[[str], bool]


def watcher_drafts(state_file: Path) -> DraftPrReader:
    """The open drafts in the PR watcher's state file, read once on the first question. A change held by the ready
    limit, or set back to draft by hand, is a draft here; a file that cannot be read holds no line back."""
    drafts: frozenset[str] | None = None

    def ask(pr: str) -> bool:
        nonlocal drafts
        if drafts is None:
            try:
                prs = json.loads(state_file.read_text(encoding="utf-8"))["prs"]
                drafts = frozenset(
                    name
                    for name, record in prs.items()
                    if (facts := record.get("facts") or {}).get("draft") is True
                    and str(facts.get("state", "")).upper() == "OPEN"
                )
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                drafts = frozenset()
        return pr in drafts

    return ask


def chained(*readers: GonePrReader) -> GonePrReader:
    def ask(pr: str) -> ModelGonePr | None:
        for reader in readers:
            gone = reader(pr)
            if gone is not None:
                return gone
        return None

    return ask


def drafts_from_config(config: Mapping[str, Any]) -> DraftPrReader:
    """The contract's ``pr_state`` block as a draft reader: the watcher's state, the one source that knows a draft."""
    return watcher_drafts(Path(str(config["watcher_state"])))


def reader_from_config(
    config: Mapping[str, Any], *, watcher_state: Path | None = None
) -> GonePrReader:
    """The contract's ``pr_state`` block as a reader: the watcher's state first, then the clones. ``watcher_state``
    replaces the configured state file."""
    return chained(
        watcher_reader(watcher_state or Path(str(config["watcher_state"]))),
        clone_reader(
            Path(str(config["clone_root"])),
            [str(ref) for ref in config["clone_refs"]],
            log_limit=int(config["clone_log_limit"]),
            timeout_seconds=int(config["git_timeout_seconds"]),
        ),
    )
