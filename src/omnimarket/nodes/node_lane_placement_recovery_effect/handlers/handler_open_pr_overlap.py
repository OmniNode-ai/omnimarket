# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane brief's open-pull-request check, ported into the node.

Judges a brief's subject against the open pull requests of its line repository and the ledger's
live holders. Three agreements with the writers of the cells (OMN-27766): ``required_cells``
writes ``supersedes`` for every covering pull request after the first, a brief marked
``kind: analysis`` gets findings as warnings, and the holder read counts the runner's lane-end
STATUS row as a lane end.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_TS = re.compile(r"^20[0-9]{2}-[01][0-9]-[0-3][0-9]T[0-2][0-9]:[0-5][0-9]:[0-5][0-9]Z$")
_PR = re.compile(r"^(?:[A-Za-z0-9_.-]+/)?([A-Za-z0-9_.-]+)#([0-9]+)$")
_ROW = re.compile(
    r"^(\S+?):([0-9]+):(20[0-9]{2}-[01][0-9]-[0-3][0-9]T[0-9:]{8}Z \| .*)$"
)


def claim_ts(value: str) -> datetime:
    if not _TS.match(value or ""):
        raise ValueError(f"not a UTC stamp: {value!r}")
    return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)


def claim_cells(row: str) -> list[str]:
    return [c.strip() for c in row.split(" | ")]


def claim_cell(cs: list[str], key: str) -> str:
    """The first token of the cell that starts with key= (a whole cell, never a substring)."""
    for c in cs[2:]:
        if c.startswith(key + "="):
            return c[len(key) + 1 :].split()[0] if c[len(key) + 1 :].split() else ""
    return ""


def ledger_grep_rows(out: str) -> list[tuple[str, list[str]]]:
    """``grep -Hn`` output over the ledger rolls and the live ledger, as (where, cells)."""
    return [
        (f"{m.group(1)}:{m.group(2)}", claim_cells(m.group(3)))
        for m in map(_ROW.match, out.splitlines())
        if m
    ]


def _cell_value(cs: list[str], key: str) -> str:
    """The whole value of the cell that starts with key= (a list such as ``pr=a#1, b#2`` keeps every token)."""
    for c in cs[2:]:
        if c.startswith(key + "="):
            return c[len(key) + 1 :]
    return ""


def _names_pr(cs: list[str], key: str, keys: tuple[str, ...]) -> bool:
    """A ``repo#n`` (or ``owner/repo#n``) among the tokens of any of the row's ``keys`` cells (``pr=``, ``prs=``, ``owns=``)."""
    want = _PR.match(key)
    return any(
        want and (got := _PR.match(tok)) and got.groups() == want.groups()
        for cell in keys
        for tok in re.split(r"[\s,;]+", _cell_value(cs, cell).replace("`", ""))
    )


_SCOPE_PR = re.compile(r"(?<![\w.-])(?:[\w.-]+/)?([\w.-]+)#(\d+)(?!\d)")


def _scope_names_pr(cs: list[str], key: str) -> bool:
    """A ``repo#n`` anywhere in the ``scope=`` sentence of a row (a lane's CLAIM often names the PR there and no ``pr=``)."""
    want = _PR.match(key)
    return bool(
        want
        and any(
            m.groups() == want.groups()
            for m in _SCOPE_PR.finditer(_cell_value(cs, "scope"))
        )
    )


def _names_branch(cs: list[str], branch: str) -> bool:
    """The branch as a whole token in any cell of the row: a ``branch=`` cell, a ``scope=`` sentence, a worktree path."""
    return len(branch) >= 8 and any(
        re.search(r"(?<![\w./-])" + re.escape(branch) + r"(?![\w.-])", c)
        for c in cs[2:]
    )


def _item_matches(kind: str, item: str, cs: list[str]) -> bool:
    if (
        kind == "lane"
    ):  # every CLAIM of one lane (a STATUS or MSG row named the PR for it)
        return claim_cell(cs, "lane") == item
    if kind == "pr-held":  # a CLAIM naming the PR in a pr= or prs= list
        return _names_pr(cs, item, ("pr", "prs")) or _scope_names_pr(cs, item)
    if kind == "worktree-held":  # a CLAIM whose worktree path ends .../<ticket>/<repo>
        wt = claim_cell(cs, "worktree").rstrip("/")
        return bool(wt) and wt.lower().endswith("/" + item.lower())
    if (
        kind == "branch-held"
    ):  # a CLAIM naming the branch anywhere: branch=, scope=, a worktree path
        return _names_branch(cs, item)
    if kind == "ticket":
        return item in claim_cell(cs, "ticket").split(",")
    if kind == "pr":
        want, got = _PR.match(item), _PR.match(claim_cell(cs, "pr") or "_")
        return bool(want and got and want.groups() == got.groups())
    if kind == "branch":
        wt = claim_cell(cs, "worktree")
        return claim_cell(cs, "branch") == item or (
            bool(wt) and wt.rstrip("/").endswith("/" + item)
        )
    wt = claim_cell(cs, "worktree")
    return bool(wt) and (wt == item or wt.rstrip("/").endswith(item.rstrip("/")))


def lane_ended_by_status(cs: list[str], lane: str) -> bool:
    """The runner's lane-end STATUS row: ``detached lane <lane> ended status=...`` written under ``lane=<lane>`` (OMN-27766).

    The runner writes it when the lane's process ends and writes no TERMINAL for a lane that ended without one, so the
    row ends the lane as a TERMINAL does."""
    return (
        len(cs) > 1
        and cs[1] == "STATUS"
        and claim_cell(cs, "lane") == lane
        and f"detached lane {lane} ended status=" in " | ".join(cs[2:])
    )


def item_verdicts(
    item: str,
    kind: str,
    grep: Callable[[str], tuple[int, str, str]],
    now: datetime,
    me: str | None = None,
    live_named: Iterable[str] = (),
    dead_after: int = 45,
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """``(verdicts, prose)``. ``grep(pattern)`` returns ``(rc, grep -Hn output, stderr)``. A verdict has ``state``
    (SELF, OWNED-LIVE, OWNED-STALE, ERROR), ``lane``, ``host``, ``claim``, ``age_min`` and the ``text`` wave prints.

    ``grep_lanes(lane_ids)`` (OMN-19998) is one read for every claiming lane's rows, in the same ``grep -Hn`` shape: it
    replaces one ``grep(lane)`` per lane, which cost a pass over the whole ledger for each of the 20,449 lanes that ever
    claimed OMN-19998. The rows it returns are those whose ``lane=`` or ``from=`` cell is one of the ids; a lane's own
    rows are filtered by that same cell either way, so the verdicts are identical. A nonzero rc is an ERROR verdict for
    every lane, as a failed per-lane grep was. A lane whose TERMINAL is among the ticket's own rows after its last CLAIM
    is closed and is not read at all (its verdict was always none), so a ticket with no open lane makes no lane read."""
    rc, out, err = grep(item)
    if rc != 0:
        return [
            {
                "state": "ERROR",
                "lane": "",
                "stderr": err,
                "text": f"item={item}: lane_brief.py grep exit {rc}; ownership UNDECIDED, do not dispatch",
            }
        ], []
    rows = ledger_grep_rows(out)
    claims = [
        (w, cs)
        for w, cs in rows
        if len(cs) > 1 and cs[1] == "CLAIM" and _item_matches(kind, item, cs)
    ]
    prose = [w for w, cs in rows if not _item_matches(kind, item, cs)]
    verdicts: list[dict[str, Any]] = []
    newest = {
        claim_cell(cs, "lane"): claim_ts(cs[0]) for _, cs in claims
    }  # a lane's last CLAIM among the ticket's own rows
    ended = {
        lane
        for _, cs in rows
        if len(cs) > 1
        and cs[1] in ("TERMINAL", "STATUS")
        and (lane := claim_cell(cs, "lane")) in newest
        and (cs[1] == "TERMINAL" or lane_ended_by_status(cs, lane))
        and claim_ts(cs[0]) >= newest[lane]
    }  # closed: its TERMINAL is among them, so its own rows are not read
    lanes = [
        lane
        for lane in dict.fromkeys(claim_cell(cs, "lane") for _, cs in claims)
        if lane and lane not in ended
    ]
    by_lane: dict[str, list[tuple[str, list[str]]]] = {}
    batch_rc, batch_err = 0, ""
    if grep_lanes is not None and lanes:
        batch_rc, batch_out, batch_err = grep_lanes(lanes)
        if batch_rc == 0:
            for w, cs in ledger_grep_rows(batch_out):
                for owner in dict.fromkeys(
                    (claim_cell(cs, "lane"), claim_cell(cs, "from"))
                ):
                    by_lane.setdefault(owner, []).append((w, cs))
    for lane in lanes:
        if grep_lanes is None:
            lrc, lout, lerr = grep(lane)
            lane_rows = ledger_grep_rows(lout) if lrc == 0 else []
        else:
            lrc, lerr, lane_rows = batch_rc, batch_err, by_lane.get(lane, [])
        if lrc != 0:
            verdicts.append(
                {
                    "state": "ERROR",
                    "lane": lane,
                    "stderr": lerr,
                    "text": f"item={item} owner={lane}: grep exit {lrc}; UNDECIDED",
                }
            )
            continue
        mine = [
            (w, cs)
            for w, cs in lane_rows
            if lane in (claim_cell(cs, "lane"), claim_cell(cs, "from"))
        ]
        claim_w, claim_cs = [c for c in claims if claim_cell(c[1], "lane") == lane][-1]
        started = claim_ts(claim_cs[0])
        if any(
            (
                (cs[1] == "TERMINAL" and claim_cell(cs, "lane") == lane)
                or lane_ended_by_status(cs, lane)
            )
            and claim_ts(cs[0]) >= started
            for _, cs in mine
        ):
            continue
        last = max(claim_ts(cs[0]) for _, cs in mine) if mine else started
        age = int((now - last).total_seconds() // 60)
        actor = claim_cell(claim_cs, "actor") or claim_cell(claim_cs, "model") or "?"
        host = claim_cell(claim_cs, "host")
        detail = (
            f"item={item} owner={lane} claim={claim_cs[0]} at={claim_w} last_row={last.strftime('%Y-%m-%dT%H:%M:%SZ')} "
            f"age_min={age} actor={actor}" + (f" host={host}" if host else "")
        )
        if me and lane == me:
            state, tail = "SELF", "this session's own CLAIM; dispatchable"
        elif lane in set(live_named) or age <= dead_after:
            state, tail = "OWNED-LIVE", f"send one MSG to {lane}; do not dispatch"
        else:
            state, tail = (
                "OWNED-STALE",
                (
                    f"no row for {age} min; route to /omni:session-resume "
                    "(relaunch with a supersedes pointer), not a fresh lane"
                ),
            )
        prs = [
            t
            for c in claim_cs[2:]
            if c.startswith("pr=")
            for t in c[3:].replace(",", " ").split()
        ]
        verdicts.append(
            {
                "state": state,
                "lane": lane,
                "host": host,
                "claim": claim_cs[0],
                "age_min": age,
                "prs": prs,
                "last_row": last.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "text": f"{detail} -> {tail}",
            }
        )
    return verdicts, prose


# OMN-25621: the install probe's ticket is standing: each install places its own probe lane on it, and a probe lane whose install rolled
# back stays a live CLAIM in a lab host's ledger copy, so reading a holder there refused the next install's probe.
STANDING_TICKETS = frozenset({"OMN-25600"})


def live_claim_problems(
    ticket: str | None,
    claim_text: str,
    grep: Callable[[str], tuple[int, str, str]],
    as_of: str | None,
    read_ticket: Callable[[str], dict[str, Any] | None],
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None = None,
) -> list[str]:
    """Why a brief for ``ticket`` (its 3a.8 CLAIM template ``claim_text``) is refused: another lane's live CLAIM holds
    it. The brief's own lane is not a holder, a CLAIM the brief supersedes (``supersedes-claim=<stamp>``) is released,
    and a ticket with children is an umbrella that no lane holds (read only when a live holder exists). ``as_of`` is
    a UTC stamp, default now."""
    if ticket in STANDING_TICKETS:
        return []  # a standing ticket has no holder
    own = re.search(r"\| lane=(\S+) \|", claim_text)
    verdicts, _ = item_verdicts(
        ticket or "",
        "ticket",
        grep,
        claim_ts(as_of) if as_of else datetime.now(UTC),
        own and own.group(1),
        grep_lanes=grep_lanes,
    )
    released = set(re.findall(r"supersedes-claim=(\S+)", claim_text))
    held = [
        v for v in verdicts if v["state"] == "OWNED-LIVE" and v["claim"] not in released
    ]
    brief_repo = claim_cell(claim_cells(claim_text), "repo")
    held = [v for v in held if not _holder_is_elsewhere(v.get("prs", []), brief_repo)]
    if (
        not ticket
        or not held
        or ((read_ticket(ticket) or {}).get("children") or {}).get("nodes")
    ):
        return []
    return [
        f"{ticket} is held by lane {v['lane']}"
        + (f" on host {v['host']}" if v["host"] else " (no host cell)")
        + (f" on {', '.join(v['prs'])}" if v.get("prs") else "")
        + f" (live CLAIM {v['claim']}, last row {v['age_min']} min ago, no TERMINAL since); send that lane one MSG, "
        f"wait for its TERMINAL, or relaunch it with supersedes-claim={v['claim']}"
        for v in held
    ]


def _holder_is_elsewhere(prs: list[str], brief_repo: str) -> bool:
    """OMN-24049: a holder whose CLAIM ``pr=`` cells all name pull requests of a repository other than the brief's ``repo=``
    does not hold this brief (a ticket can carry one pull request per repository). No ``pr=`` cell, or no ``repo=`` cell in
    the brief, or any ``pr=`` in the brief's own repository: the holder holds it."""
    repos = {pr.split("#", 1)[0] for pr in prs if "#" in pr}
    return bool(
        brief_repo
        and prs
        and repos
        and len(repos) == len([p for p in prs if "#" in p])
        and brief_repo not in repos
    )


@dataclass(frozen=True)
class ModelOpenPrRecord:
    """One open or draft pull request the watcher state holds; key like "omnimarket#1636"."""

    key: str
    state: str
    draft: bool
    title: str
    head_ref: str
    body: str = ""
    files: tuple[str, ...] | None = None
    queued: bool = False  # the watcher record's top-level ``queued``: the pull request sits in the merge queue
    queue_position: int | None = (
        None  # the watcher record's ``queue.position`` (None when it holds none)
    )


@dataclass(frozen=True)
class ModelBriefSubject:
    """What the brief's prose names: the ticket, its branch, the files it touches and the PRs it supersedes."""

    ticket: str | None
    branch: str | None
    files: tuple[str, ...]
    supersedes: tuple[str, ...]
    continues: tuple[str, ...] = ()
    cites: tuple[
        str, ...
    ] = ()  # ``cites-pr=<repo>#<n>``: the Task names the pull request to read it, never to work on it
    named: tuple[
        str, ...
    ] = ()  # the repo#n keys the Task section names (``repo#n``, ``owner/repo#n`` or a bare ``#n`` of the brief's repo)
    queued_ack: tuple[
        str, ...
    ] = ()  # ``queued-pr-ack=<repo>#<n>``: the brief accepts that the continued PR is in the merge queue


@dataclass(frozen=True)
class ModelOpenPrOverlay:
    """The overlay's values: which kinds refuse, which warn, how many are listed and the watcher-state age bound."""

    refuse_on: tuple[str, ...]
    warn_on: tuple[str, ...]
    max_listed: int
    state_max_age_s: int


@dataclass(frozen=True)
class ModelOpenPrOverlapRequest:
    """The brief's subject, the open-PR records and the overlay the check judges against."""

    repo: str
    subject: ModelBriefSubject
    ticket_is_umbrella: bool
    prs: tuple[ModelOpenPrRecord, ...]
    state_age_s: int | None
    overlay: ModelOpenPrOverlay
    holders: Mapping[str, tuple[str, ...]] = field(
        default_factory=dict
    )  # continued PR key -> its live holders, as text
    claim_prs: tuple[
        str, ...
    ] = ()  # the repo#n keys of the brief's CLAIM template pr= cell (the lane's own CLAIM names its PR)


@dataclass(frozen=True)
class ModelOpenPrOverlapResult:
    """The refusals and warnings the check names, and how many pull requests it examined."""

    refusals: tuple[str, ...]
    warnings: tuple[str, ...]
    checked: int
    own: tuple[
        str, ...
    ] = ()  # the pull requests the brief continues as the lane's own (``continues-pr=``)
    derived: tuple[
        str, ...
    ] = ()  # the pull requests no live lane holds whose ``cites-pr=`` cell the caller writes into the brief (OMN-20788)


# The values the lane-brief overlay held: which kinds refuse, which warn, the listing cap and the watcher-state age bound.
DEFAULT_OPEN_PR_OVERLAY = ModelOpenPrOverlay(
    refuse_on=("branch", "ticket"),
    warn_on=("files",),
    max_listed=5,
    state_max_age_s=900,
)

_OPEN_PR_WORKTREE_RE = re.compile(r"git worktree add \S+ -b (\S+)")
_OPEN_PR_BRANCH_RE = re.compile(r"\bbranch[= ]+(omn-[0-9]+-[A-Za-z0-9._/-]+)")
_OPEN_PR_FILE_RE = re.compile(
    r"\b(?:plugins|src|tests|contracts)/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+\b"
)
_OPEN_PR_SUPERSEDES_RE = re.compile(r"supersedes-pr=([A-Za-z0-9_.-]+#[0-9]+)")
_OPEN_PR_CONTINUES_RE = re.compile(r"continues-pr=([A-Za-z0-9_.-]+#[0-9]+)")
_OPEN_PR_QUEUED_ACK_RE = re.compile(r"queued-pr-ack=([A-Za-z0-9_.-]+#[0-9]+)")
_OPEN_PR_CITES_RE = re.compile(r"cites-pr=([A-Za-z0-9_.-]+#[0-9]+)")
_OPEN_PR_TASK_RE = re.compile(
    r"^## 2\. Task\b[^\n]*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL
)
_OPEN_PR_NAMED_RE = re.compile(r"(?<![\w./#-])(?:[\w.-]+/)?([\w.-]*)#([0-9]+)(?![\w-])")
# the remote-lane runner's own reading of a CLAIM line's pr= cell (onex_remote_lane.BRIEF_CLAIM_RE, CELL_PR_RE, PR_REF_RE); a test holds the two equal
_CLAIM_LINE_RE = re.compile(r"\| CLAIM \| lane=([^\s|]+) \|(.*)$", re.MULTILINE)
_CELL_PR_RE = re.compile(r"(?:^|\|) *pr=([^\s|\"]+)")
_PR_REF_RE = re.compile(r"^[A-Za-z0-9_.-]+#[0-9]+$")
_OPEN_PR_HOLD_MINUTES = (
    120  # a lane whose newest row is older does not hold the pull request it continues
)
_OPEN_PR_KINDS = ("branch", "ticket", "files")
_STACKED_PARENT_RE = re.compile(
    r"^[ \t]*Stacked-Parent:[ \t]*(?:[\w.-]+/)?([\w.-]*)#([0-9]+)",
    re.MULTILINE | re.IGNORECASE,
)


def _stacked_parents(pr: ModelOpenPrRecord, repo: str) -> frozenset[str]:
    """The ``repo#n`` keys the pull request's own body names on a ``Stacked-Parent:`` line (a bare ``#n`` is ``repo``'s)."""
    return frozenset(
        f"{m.group(1) or repo}#{m.group(2)}"
        for m in _STACKED_PARENT_RE.finditer(pr.body)
    )


def _stacked_with_continued(
    request: ModelOpenPrOverlapRequest, pr: ModelOpenPrRecord
) -> str | None:
    """The continued pull request this one is stacked on, or the parent of (a ``Stacked-Parent:`` line in either body), else None."""
    by_key = {p.key: p for p in request.prs}
    for key in request.subject.continues:
        continued = by_key.get(key)
        if continued is not None and (
            key in _stacked_parents(pr, request.repo)
            or pr.key in _stacked_parents(continued, request.repo)
        ):
            return key
    return None


def claim_template_prs(claim_text: str, lane: str) -> tuple[str, ...]:
    """The ``repo#n`` keys the remote-lane runner copies from the brief's CLAIM line for ``lane`` into the lane's CLAIM
    (``claim_identity``): that lane's own CLAIM line only, the ``pr=`` cell, comma-split, each a bare ``repo#n``."""
    cells = [
        m.group(2) for m in _CLAIM_LINE_RE.finditer(claim_text) if m.group(1) == lane
    ]
    return tuple(
        dict.fromkeys(
            p
            for c in cells
            for v in _CELL_PR_RE.findall(c)
            for p in v.split(",")
            if _PR_REF_RE.match(p)
        )
    )


def task_named_prs(prose: str, repo: str) -> tuple[str, ...]:
    """The pull requests the brief's Task section (``## 2. Task``) names: ``repo#n``, ``owner/repo#n`` or a bare ``#n`` (read as ``repo``'s)."""
    task = _OPEN_PR_TASK_RE.search(prose)
    return tuple(
        dict.fromkeys(
            f"{m.group(1) or repo}#{m.group(2)}"
            for m in _OPEN_PR_NAMED_RE.finditer(task.group(1) if task else "")
        )
    )


def brief_named_prs(prose: str, repo: str) -> tuple[str, ...]:
    """The ``repo#n`` keys of ``repo`` that ``prose`` names (``repo#n`` or ``owner/repo#n``; a bare ``#n`` is no key), OMN-27736."""
    return tuple(
        dict.fromkeys(
            f"{m.group(1)}#{m.group(2)}"
            for m in _OPEN_PR_NAMED_RE.finditer(prose)
            if m.group(1) == repo
        )
    )


def open_pr_subject(
    prose: str, ticket: str | None, repo: str = ""
) -> ModelBriefSubject:
    """The brief's subject: its branch, the files it names, the pull requests it supersedes, continues or cites, and those its Task names."""
    m = _OPEN_PR_WORKTREE_RE.search(prose) or _OPEN_PR_BRANCH_RE.search(prose)
    branch = m.group(1) if m else None
    files = tuple(sorted(set(_OPEN_PR_FILE_RE.findall(prose))))
    supersedes = tuple(_OPEN_PR_SUPERSEDES_RE.findall(prose))
    return ModelBriefSubject(
        ticket,
        branch,
        files,
        supersedes,
        tuple(_OPEN_PR_CONTINUES_RE.findall(prose)),
        tuple(_OPEN_PR_CITES_RE.findall(prose)),
        task_named_prs(prose, repo) if repo else (),
        tuple(_OPEN_PR_QUEUED_ACK_RE.findall(prose)),
    )


def open_prs_in_state(
    records: Mapping[str, Mapping[str, Any]], repo: str
) -> tuple[ModelOpenPrRecord, ...]:
    """The watcher state's open pull requests for one repo, sorted by pull request number."""
    out: list[ModelOpenPrRecord] = []
    for key, rec in records.items():
        facts = rec.get("facts") or {}
        if facts.get("state") != "OPEN" or not key.startswith(repo + "#"):
            continue
        queue = rec.get("queue")
        position = queue.get("position") if isinstance(queue, Mapping) else None
        out.append(
            ModelOpenPrRecord(
                key=key,
                state="OPEN",
                draft=bool(facts.get("draft")),
                title=str(facts.get("title") or ""),
                head_ref=str(facts.get("head_ref") or ""),
                body=str(facts.get("body") or ""),
                files=None,
                queued=bool(rec.get("queued")),
                queue_position=position
                if isinstance(position, int) and not isinstance(position, bool)
                else None,
            )
        )
    return tuple(sorted(out, key=lambda r: int(r.key.rsplit("#", 1)[1])))


def _ticket_hit(ticket: str, pr: ModelOpenPrRecord) -> bool:
    """The ticket id, whole-id and case-insensitive, in the title or the head ref (never the body)."""
    pat = re.compile(
        r"(?<![A-Za-z0-9])" + re.escape(ticket) + r"(?![0-9])", re.IGNORECASE
    )
    return bool(pat.search(pr.title)) or bool(pat.search(pr.head_ref))


def _file_hits(subject: ModelBriefSubject, pr: ModelOpenPrRecord) -> list[str]:
    """The brief's files the pull request names: in its file list, or as a substring of its body when it has none."""
    if pr.files is not None:
        have = set(pr.files)
        return [f for f in subject.files if f in have]
    return [f for f in subject.files if f in pr.body]


def _hit_kinds(
    request: ModelOpenPrOverlapRequest, pr: ModelOpenPrRecord
) -> tuple[list[str], list[str]]:
    """(the kinds the pull request covers the brief by, the brief's files it names). The ticket never matches a body
    (bodies cite many ids) and an umbrella ticket covers work no single pull request may claim."""
    subject = request.subject
    kinds: list[str] = []
    if subject.branch is not None and pr.head_ref == subject.branch:
        kinds.append("branch")
    if (
        subject.ticket is not None
        and not request.ticket_is_umbrella
        and _ticket_hit(subject.ticket, pr)
    ):
        kinds.append("ticket")
    file_hits = _file_hits(subject, pr)
    if file_hits:
        kinds.append("files")
    return kinds, file_hits


def _open_pr_capped(lines: list[str], limit: int) -> list[str]:
    """At most ``limit`` lines, then one ``and k more`` line naming the count the cap cut."""
    kept = lines[:limit]
    if len(lines) > limit:
        kept.append(f"and {len(lines) - limit} more")
    return kept


class HandlerOpenPrOverlap:
    """Judge a brief's subject against the open pull requests, naming the refusals and warnings the overlay calls for."""

    def handle(self, request: ModelOpenPrOverlapRequest) -> ModelOpenPrOverlapResult:
        return self.judge(request)

    @staticmethod
    def judge(request: ModelOpenPrOverlapRequest) -> ModelOpenPrOverlapResult:
        overlay = request.overlay
        refusals: list[str] = []
        unnamed: list[
            str
        ] = []  # the "names an open pull request with no continues-pr" keys: never capped, so one brief fixes them all (OMN-26900)
        warnings: list[str] = []
        checked = 0
        own: list[str] = []
        derived: list[str] = []
        open_keys = {pr.key for pr in request.prs if pr.state == "OPEN"}
        for key in request.subject.continues:
            if key not in open_keys:
                warnings.append(
                    f"continues-pr={key} names no open pull request in the watcher state; nothing is carried as the lane's own"
                )
        for pr in request.prs:
            if (
                pr.state != "OPEN"
                or not pr.key.startswith(request.repo + "#")
                or pr.key in request.subject.supersedes
            ):
                continue
            checked += 1
            if (
                pr.key in request.subject.named
                and pr.key not in request.subject.continues
                and pr.key not in request.subject.cites
            ):
                if not request.holders.get(
                    pr.key
                ):  # the cell is paperwork: derived as a cite, refused only while a live lane holds the pull request
                    derived.append(pr.key)
                    warnings.append(
                        f"derived cites-pr={pr.key} for the open pull request the Task names ({pr.title}); no live lane holds it"
                    )
                    continue
                unnamed.append(pr.key)
                refusals.append(
                    f"the Task names open {'draft ' if pr.draft else ''}pull request {pr.key} ({pr.title}) with no continues-pr={pr.key}, "
                    f"supersedes-pr={pr.key} or cites-pr={pr.key}: name it with continues-pr= when this brief continues it (the pr= cell "
                    "of its CLAIM then holds it against every later brief), supersedes-pr= when it replaces it, or cites-pr= when the brief only reads it"
                    + "".join(
                        f"; it is held by {h}" for h in request.holders.get(pr.key, ())
                    )
                )
                continue
            if (
                pr.key in request.subject.continues
                and pr.queued
                and pr.key not in request.subject.queued_ack
            ):
                at = (
                    f" (queue position {pr.queue_position})"
                    if pr.queue_position is not None
                    else ""
                )
                refusals.append(
                    f"continues-pr={pr.key} names a pull request in the merge queue{at}: a push to it is refused by GitHub (GH006) "
                    "while it is queued. Open a side-branch follow-up pull request instead, or add "
                    f"queued-pr-ack={pr.key} to the brief when the lane means to continue it after it leaves the queue"
                )
                continue
            if (
                pr.key in request.subject.continues
            ):  # continues-pr= lifts the refusal only while no other live lane holds the PR
                held = request.holders.get(pr.key, ())
                if held:
                    refusals.extend(
                        f"{pr.key} ({pr.title}) is held by {h}; continues-pr never lifts a pull request a live lane holds: "
                        "send that lane one MSG or wait for its TERMINAL"
                        for h in held
                    )
                elif pr.key in request.claim_prs:
                    own.append(pr.key)
                continue
            kinds, file_hits = _hit_kinds(request, pr)
            if not kinds:
                continue
            draft = "draft " if pr.draft else ""
            stacked = (
                _stacked_with_continued(request, pr) if kinds == ["ticket"] else None
            )
            if (
                stacked is not None
            ):  # OMN-24002: a ticket-only hit on the continued PR's stacked parent or child is the same work in order, not a duplicate
                warnings.append(
                    f"open {draft}pull request {pr.key} ({pr.title}) shares ticket {request.subject.ticket} with this brief and is stacked with the continued {stacked} (a Stacked-Parent line); read it before dispatch"
                )
                continue
            named = [
                f"branch {request.subject.branch}"
                if k == "branch"
                else f"ticket {request.subject.ticket}"
                if k == "ticket"
                else f"file {file_hits[0]}"
                for k in kinds
            ]
            if any(k in overlay.refuse_on for k in kinds):
                # OMN-24239: a ticket-only hit is most often another unit of work under an umbrella ticket; stacking it on the one
                # open pull request serialised every settings-store reader behind omnibase_infra#6592 on 2026-12-08.
                ticket_id = request.subject.ticket
                child = (
                    "when this brief is another unit of work than that pull request (another reader, service or file), give it a child ticket of "
                    f"{ticket_id} (/omni:create-ticket with parent={ticket_id}) and queue it under that ticket; otherwise "
                    if kinds == ["ticket"]
                    else ""
                )
                cited = (
                    f" (cites-pr={pr.key} only reads it and never lifts a ticket overlap)"
                    if pr.key in request.subject.cites
                    else ""
                )
                refusals.append(
                    f"an open {draft}pull request {pr.key} ({pr.title}) already covers this change by {' and '.join(named)}{cited}: {child}extend that pull request, or name it with supersedes-pr={pr.key} in the brief when this brief replaces it, or continues-pr={pr.key} when this brief continues it and no other live lane holds it"
                )
            elif any(k in overlay.warn_on for k in kinds):
                warnings.append(
                    f"open {draft}pull request {pr.key} ({pr.title}) overlaps this brief by {' and '.join(named)}; read it before dispatch"
                )
        unnamed_lines = [
            line for line in refusals if line.startswith("the Task names open ")
        ]
        others = _open_pr_capped(
            [line for line in refusals if not line.startswith("the Task names open ")],
            overlay.max_listed,
        )
        refusals = unnamed_lines + others
        if unnamed:
            refusals.append("ready: " + " ".join(f"cites-pr={key}" for key in unnamed))
        warnings = _open_pr_capped(warnings, overlay.max_listed)
        if request.state_age_s is None or request.state_age_s > overlay.state_max_age_s:
            age = (
                "of unknown age"
                if request.state_age_s is None
                else f"{request.state_age_s}s old"
            )
            warnings.append(
                f"open pull requests were read from a watcher state {age} (bound {overlay.state_max_age_s}); the open-PR check may miss a pull request opened since"
            )
        return ModelOpenPrOverlapResult(
            tuple(refusals),
            tuple(warnings),
            checked,
            tuple(own),
            tuple(dict.fromkeys(derived)),
        )


_LANDING_LANES = frozenset(
    {"landing-controller"}
)  # drain_map.LANDING_LANES: a lane's MSG to one is its handoff record
_HAND_BACK = re.compile(
    r"\bhand(?:ing|ed)?\s+(?:it\s+)?back\b|\breturn(?:ing|ed)?\s+(?:it\s+)?to\b(?!\s+green\b)",
    re.I,
)  # drain_map.HAND_BACK_RE (a CI "returned to green" hands nothing back); the test holds them equal


def _row_hands_pr_off(cs: list[str], key: str) -> bool:
    """A row that gives the PR away, by the drain map's rules (``drain_map.handed_off``): a ``handed-off=`` cell naming it, or a MSG to
    the landing controller naming it in ``pr=``/``prs=`` (the handoff record; ``needs=`` is not read, a request to a peer is no handoff)."""
    if _names_pr(cs, key, ("handed-off",)):
        return True
    to = {t.strip("` ") for t in re.split(r"[\s,;]+", _cell_value(cs, "to"))}
    return (
        len(cs) > 1
        and cs[1] == "MSG"
        and bool(to & _LANDING_LANES)
        and _names_pr(cs, key, ("pr", "prs"))
    )


def _row_hands_back_pr(cs: list[str], key: str) -> bool:
    """A MSG whose words hand the PR back (``drain_map.HAND_BACK_RE``) and name it as ``repo#n``."""
    text, want = " | ".join(cs), _PR.match(key)
    return bool(
        want
        and _HAND_BACK.search(text)
        and any(m.groups() == want.groups() for m in _SCOPE_PR.finditer(text))
    )


def _to_lanes(cs: list[str]) -> list[str]:
    """The lanes a MSG's ``to=`` cell names, as ``drain_map.msg_recipients`` reads it: comma-separated, backticks stripped, the first word
    of each; a broadcast, the operator and the landing controller are no worker lane."""
    tokens = [
        words[0]
        for part in _cell_value(cs, "to").replace("`", "").split(",")
        if (words := part.split())
    ]
    return [
        t for t in tokens if t not in {"all", "operator"} and t not in _LANDING_LANES
    ]


def _pr_row_lanes(
    key: str, grep: Callable[[str], tuple[int, str, str]]
) -> tuple[list[str], dict[str, tuple[str, str]], str]:
    """``(lanes, released, failed)``. The lanes a STATUS row (``pr=``, ``prs=``) or a MSG ``owns=`` route (to its ``to=`` lane) names this
    pull request for; each is then read for an open CLAIM and a live row like any holder. A MSG's sender is read for release only, never as
    a holder (a dispatcher's ``pr=`` MSG routes the PR, it holds nothing). A lane whose newest row naming the PR hands it off
    (``_row_hands_pr_off``) has released it, and a hand-back MSG releases only a hold that came from an ``owns=`` route (``drain_map.
    routing_closed_after``): ``released`` maps the lane to ``(that row's stamp, "off" or "back")``. A handoff ("off") releases every CLAIM
    of the lane written before it; a hand-back ("back") releases the route-given hold alone, never the lane's own CLAIM hold by branch,
    ticket or worktree. A CLAIM the lane writes after either holds the PR again only through a read that matches the PR by ``pr=``, scope,
    branch, ticket or worktree (``open_pr_holders``), never because the lane claimed something else.
    ``failed`` is why the ledger read of the PR's number failed ("" when it read), never read as no rows."""
    pattern = "#" + key.rsplit("#", 1)[-1]
    rc, out, err = grep(pattern)
    if rc != 0:
        return (
            [],
            {},
            f"lane_brief.py grep exit {rc} for {pattern}: {err.strip()[:120]}; ownership UNDECIDED",
        )
    lanes: dict[str, None] = {}
    released: dict[str, tuple[str, str]] = {}
    direct: set[str] = set()  # lanes holding by their own CLAIM or STATUS row
    routed: set[str] = set()  # lanes holding by a MSG owns= route
    for _, cs in sorted(ledger_grep_rows(out), key=lambda row: row[1][0]):
        kind, ts = (cs[1] if len(cs) > 1 else ""), cs[0]
        if kind == "MSG":
            if _names_pr(cs, key, ("owns",)):
                for lane in _to_lanes(cs):
                    lanes[lane] = None
                    routed.add(lane)
                    released.pop(lane, None)
            if not (sender := claim_cell(cs, "from")):
                continue
            if _row_hands_pr_off(cs, key):
                released[sender] = (ts, "off")
                direct.discard(sender)
                routed.discard(sender)
            elif sender in routed and _row_hands_back_pr(cs, key):
                routed.discard(sender)
                if sender not in direct:
                    released[sender] = (ts, "back")
        elif (lane := claim_cell(cs, "lane")) and (
            (kind == "STATUS" and _names_pr(cs, key, ("pr", "prs", "handed-off")))
            or (
                kind == "CLAIM"
                and (_names_pr(cs, key, ("pr", "prs")) or _scope_names_pr(cs, key))
            )
        ):
            lanes[lane] = None
            if _row_hands_pr_off(cs, key):
                released[lane] = (ts, "off")
                direct.discard(lane)
                routed.discard(lane)
            else:
                released.pop(lane, None)
                direct.add(lane)
    return list(lanes), released, ""


def _released_hold(release: tuple[str, str] | None, kind: str, claim: str) -> bool:
    """Whether a lane's release (``_pr_row_lanes``) frees this verdict. The ``lane`` read (every CLAIM of a lane a row named the PR for) is
    freed by either release, whenever the CLAIM was written: a later CLAIM holds the PR again only through the pr=, scope, branch, ticket or
    worktree reads. A handoff frees the CLAIMs written before it on every read; a hand-back frees nothing but the route's own ``lane`` read."""
    if release is None:
        return False
    stamp, how = release
    return kind == "lane" or (how == "off" and claim_ts(claim) <= claim_ts(stamp))


def open_pr_holders(
    key: str,
    head_ref: str,
    title: str,
    claim_text: str,
    grep: Callable[[str], tuple[int, str, str]] | None,
    as_of: str | None,
    read_ticket: Callable[[str], dict[str, Any] | None],
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None,
) -> tuple[str, ...]:
    """The live holders of a pull request the brief continues: another lane with an open CLAIM and a row inside
    ``_OPEN_PR_HOLD_MINUTES`` naming the PR (a ``repo#n`` in a ``pr=`` or ``prs=`` list), its ticket, or its branch (a
    ``branch=`` cell, a ``scope=`` sentence, a worktree path), or whose STATUS (``pr=``/``prs=``) or MSG (``owns=``) row names it. The brief's own lane is never one, and
    a failed read of the PR's number is a holder, not no rows;
    the one reader of live CLAIMs is ``item_verdicts``. A ledger that cannot be read holds the PR (never a silent lift)."""
    if grep is None:
        return ("a ledger nobody read (open_pr_check got no ledger reader)",)
    own = re.search(r"\| lane=(\S+) \|", claim_text)
    now = claim_ts(as_of) if as_of else datetime.now(UTC)
    items = (
        [(key, "pr-held"), (head_ref, "branch-held")]
        if head_ref
        else [(key, "pr-held")]
    )
    row_lanes, released, failed = _pr_row_lanes(key, grep)
    items += [(lane, "lane") for lane in row_lanes]
    repo = key.split("#")[0]
    items += [
        (t, "ticket")
        for t in dict.fromkeys(
            m.upper()
            for m in re.findall(r"OMN-[0-9]+", f"{title} {head_ref}", re.IGNORECASE)
        )
    ]
    items += [
        (f"{t}/{repo}", "worktree-held")
        for t in dict.fromkeys(
            m.upper()
            for m in re.findall(r"OMN-[0-9]+", f"{title} {head_ref}", re.IGNORECASE)
        )
    ]
    found: dict[str, str] = (
        {"#" + key.rsplit("#", 1)[-1]: f"a ledger read that failed ({failed})"}
        if failed
        else {}
    )
    for item, kind in items:
        verdicts, _ = item_verdicts(
            item,
            kind,
            grep,
            now,
            own and own.group(1),
            dead_after=_OPEN_PR_HOLD_MINUTES,
            grep_lanes=grep_lanes,
        )
        for v in verdicts:
            if v["state"] == "ERROR":
                found.setdefault(
                    v.get("lane") or item, f"a ledger read that failed ({v['text']})"
                )
            elif v["state"] == "OWNED-LIVE" and not _released_hold(
                released.get(v["lane"]), kind, v["claim"]
            ):
                if kind == "ticket" and (read_ticket(item) or {}).get(
                    "children", {}
                ).get("nodes"):
                    continue  # an umbrella ticket is held by no lane, as in the live-CLAIM check
                found.setdefault(
                    v["lane"],
                    f"lane {v['lane']}"
                    + (f" on host {v['host']}" if v["host"] else "")
                    + f" (live CLAIM {v['claim']}, newest row {v['last_row']}, {v['age_min']} min ago, no TERMINAL since)",
                )
    return tuple(found.values())


_HEAD_STATE_ACK_RE = re.compile(
    r"\bhead-state-ack=([A-Za-z0-9_.-]+#[0-9]+):([0-9a-f]{7,40})\b"
)
_RETIRED_BLOCKER_RE = re.compile(
    r"already on dev|duplicate|superseded|retired", re.IGNORECASE
)
_TERMINAL_HEAD_RE = re.compile(
    r"\bhead=([0-9a-f]{7,40})\b|\b(?:head|at)\s+([0-9a-f]{7,40})\b", re.IGNORECASE
)


def retired_head_problems(
    keys: Iterable[str],
    heads: Mapping[str, str],
    prose: str,
    grep: Callable[[str], tuple[int, str, str]] | None,
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None,
) -> tuple[str, ...]:
    """Why a brief names a pull request at a head the newest TERMINAL of its lanes already retired (OMN-26869).

    A pull request whose newest TERMINAL is ``outcome=blocked`` with a ``blocker=`` saying already on dev, duplicate, superseded or
    retired was redriven every hour by lanes that each re-found it. The TERMINALs read are those naming the pull request in their text
    and those of every lane whose CLAIM names it in ``pr=`` (one ``grep`` of ``#<n>`` and one ``grep_lanes`` pass for all of them, so
    the reads do not grow with the lanes). A TERMINAL's head is the sha its ``head=`` cell or its text gives after ``head`` or ``at``;
    one that names none was written at the head the pull request still has. It is lifted by a new head (that TERMINAL names another
    sha than ``heads[key]``) or by ``head-state-ack=<repo>#<n>:<sha>`` in the brief, the sha being the current head."""
    acks = {m.group(1): m.group(2) for m in _HEAD_STATE_ACK_RE.finditer(prose)}
    out: list[str] = []
    for key in keys:
        head, want = heads.get(key, ""), _PR.match(key)
        if not head or not want or grep is None or head.startswith(acks.get(key, "\0")):
            continue
        rc, text, err = grep("#" + want.group(2))
        if rc not in (0, 1):
            out.append(
                f"{key}: the ledger read for its retired-head check failed ({err.strip()[:160]})"
            )
            continue
        rows = ledger_grep_rows(text)
        lanes = sorted(
            {
                lane
                for _, cs in rows
                if len(cs) > 1
                and cs[1] == "CLAIM"
                and _names_pr(cs, key, ("pr", "prs"))
                and (lane := claim_cell(cs, "lane"))
            }
        )
        if lanes and grep_lanes is not None:
            rc, text2, err = grep_lanes(lanes)
            if rc not in (0, 1):
                out.append(
                    f"{key}: the ledger read for its retired-head check failed ({err.strip()[:160]})"
                )
                continue
            rows += ledger_grep_rows(text2)
        terminals: dict[tuple[str, str], list[str]] = {}
        for where, cs in rows:
            if len(cs) < 2 or cs[1] != "TERMINAL" or not _TS.match(cs[0]):
                continue
            row = " | ".join(cs)
            if (
                claim_cell(cs, "lane") in lanes
                or re.search(rf"(?<![\w-])PR {want.group(2)}(?!\d)", row)
                or any(m.groups() == want.groups() for m in _SCOPE_PR.finditer(row))
            ):
                terminals[(cs[0], where)] = cs
        if not terminals:
            continue
        cs = terminals[max(terminals)]
        blocker = _cell_value(cs, "blocker")
        if claim_cell(cs, "outcome") != "blocked" or not _RETIRED_BLOCKER_RE.search(
            blocker
        ):
            continue
        shown = [
            g.lower()
            for m in _TERMINAL_HEAD_RE.finditer(" | ".join(cs))
            for g in m.groups()
            if g
        ]
        if shown and not any(head.startswith(g) for g in shown):
            continue  # the newest TERMINAL was written at an earlier head: this head has not been judged
        out.append(
            f"{key} is at head {head[:12]} where its newest TERMINAL ({cs[0]}, lane {claim_cell(cs, 'lane')}) is outcome=blocked with blocker "
            f"'{blocker[:120]}': it is retired at this head; read it and, if the head is still live work, add `head-state-ack={key}:{head[:12]}` to the brief"
        )
    return tuple(out)


def required_cells(
    ticket: str,
    repo: str,
    *,
    flags_of: Callable[[dict[str, Any]], list[str]],
    issue: dict[str, Any] | None,
    prs: Mapping[str, Mapping[str, Any]],
    claim_text: str,
    grep: Callable[[str], tuple[int, str, str]] | None,
    as_of: str | None,
    read_ticket: Callable[[str], dict[str, Any] | None],
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None = None,
    brief: str = "",
) -> dict[str, list[str]]:
    """The cells a queue line for ``ticket`` in ``repo`` must carry before it is written (OMN-19998, five whys of the placement refusals).

    The same reads the placement check makes: the ticket's Linear flags (``flags_of`` is the check's ``ticket_flags``, which gives the
    ``ticket-state-ack`` rule), the open pull requests of the line's own repository in the PR watcher state (``prs``, its ``prs``
    object; another repository's never count) that the ticket's title or head ref names, and the live CLAIM holders of each
    (``open_pr_holders``). A pull request no live lane holds is continued (``continues-pr=``, the lowest number) or superseded
    (``supersedes-pr=``, every other: a brief that cites it is refused for the ticket overlap and one that supersedes
    it is not, OMN-27766); one a live lane holds puts the line on hold with the holder, and nothing is written for it.
    An umbrella ticket (one with children, the rule ``open_pr_holders`` and the live-CLAIM check already use) names dozens of
    unrelated pull requests, so a line on it judges only the pull requests ``brief`` names as ``repo#n`` (OMN-27736); one live
    landing lane on any other pull request of the ticket never holds it. Returns ``acks`` (the ``ticket-state-ack=`` cells), ``continues``, ``supersedes`` and ``held`` (``repo#n: holder`` texts)."""
    acks = [
        f"ticket-state-ack={ticket}:{flag}"
        for flag in (flags_of(issue) if issue else [])
    ]
    held: list[str] = []
    free: list[str] = []
    umbrella = bool(((issue or {}).get("children") or {}).get("nodes"))
    named = set(brief_named_prs(brief, repo))
    for pr in (
        p
        for p in open_prs_in_state(prs, repo)
        if _ticket_hit(ticket, p) and (not umbrella or p.key in named)
    ):
        holders = open_pr_holders(
            pr.key,
            pr.head_ref,
            pr.title,
            claim_text,
            grep,
            as_of,
            read_ticket,
            grep_lanes,
        )
        held += [f"{pr.key}: {h}" for h in holders]
        free += [] if holders else [pr.key]
    return {"acks": acks, "continues": free[:1], "supersedes": free[1:], "held": held}


def open_pr_watcher_state(
    reader_script: Path, now: datetime | None = None
) -> tuple[Mapping[str, Any] | None, int | None, str]:
    """(the PR watcher state's ``prs`` object, its age in seconds, why it is unread). The path is the PR reader's own
    resolver (``pr_state_local.state_path``), so this reads the file every other local PR read reads."""
    try:
        spec = importlib.util.spec_from_file_location(
            "pr_state_local_for_open_pr_check", reader_script
        )
        if spec is None or spec.loader is None:
            return None, None, f"no PR reader at {reader_script}"
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        raw = json.loads(Path(module.state_path()).read_text(encoding="utf-8"))
        tick = datetime.strptime(str(raw["last_tick"]), "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, None, f"{type(exc).__name__}: {str(exc)[:160]}"
    return (
        raw.get("prs") or {},
        int(((now or datetime.now(UTC)) - tick).total_seconds()),
        "",
    )


_ANALYSIS_KIND_RE = re.compile(
    r"^[ \t]*kind:[ \t]*analysis\b", re.MULTILINE | re.IGNORECASE
)


def brief_is_analysis(prose: str) -> bool:
    """A brief marked ``kind: analysis`` on a line of its own: it reads and reports, and opens no pull request (OMN-27766)."""
    return _ANALYSIS_KIND_RE.search(prose) is not None


def open_pr_check(
    prose: str,
    ticket: str | None,
    claim_text: str,
    read_ticket: Callable[[str], dict[str, Any] | None],
    reader_script: Path,
    overlay: ModelOpenPrOverlay | None = None,
    now: datetime | None = None,
    grep: Callable[[str], tuple[int, str, str]] | None = None,
    as_of: str | None = None,
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None = None,
) -> ModelOpenPrOverlapResult:
    """The lane-brief check's whole read: the brief's repo (its CLAIM template's repo= cell), the open pull requests of
    that repo, and the verdict. A watcher state or overlay that cannot be read is a warning naming why, never a pass
    that says nothing. The ticket's children are read only when a ticket match would refuse (an umbrella ticket has
    many open pull requests and none of them covers it); a ticket Linear does not answer for is not one, as in the live-CLAIM check."""
    repo = re.search(r"\| repo=(\S+) \|", claim_text)
    lane = re.search(r"\| lane=(\S+) \|", claim_text)
    subject = open_pr_subject(prose, ticket, repo.group(1) if repo else "")
    claim_prs = claim_template_prs(claim_text, lane.group(1) if lane else "")
    # the cell is required for every continues-pr= key, before any read that can fail: the lane's own CLAIM must name the PR, or no later brief reads its hold
    missing = tuple(
        f"{key} is continued by this brief but its CLAIM template carries no pr={key} cell: add it to the 3a.8 CLAIM (the remote-lane "
        "runner copies it into the lane's CLAIM, where every later brief's holder read finds it)"
        for key in subject.continues
        if key not in claim_prs
    )

    def key_only(keys: Iterable[str]) -> tuple[str, ...]:
        """The holder read with no head branch or title (the PR is not in a state this check can read): a live CLAIM naming the key still holds it."""
        return tuple(
            f"{key} is held by {h}; continues-pr never lifts a pull request a live lane holds: send that lane one MSG or wait for its TERMINAL"
            for key in keys
            for h in open_pr_holders(
                key, "", "", claim_text, grep, as_of, read_ticket, grep_lanes
            )
        )

    retired: list[str] = []
    analysis = brief_is_analysis(prose)

    def judged(
        result: ModelOpenPrOverlapResult, unread: Iterable[str] | None = None
    ) -> ModelOpenPrOverlapResult:
        held = key_only(subject.continues if unread is None else unread)
        refusals = missing + held + tuple(retired) + result.refusals
        if analysis:  # OMN-27766: an analysis line opens no pull request, so overlap and holder findings are read, never refused
            return replace(
                result,
                refusals=(),
                warnings=tuple(f"analysis brief, not refused: {r}" for r in refusals)
                + result.warnings,
            )
        return replace(result, refusals=refusals)

    if repo is None:
        return judged(
            ModelOpenPrOverlapResult(
                (),
                (
                    "open pull requests were not checked: the CLAIM template names no repo",
                ),
                0,
            )
        )
    overlay = overlay or DEFAULT_OPEN_PR_OVERLAY
    prs, age, why = open_pr_watcher_state(reader_script, now)
    if prs is None:
        return judged(
            ModelOpenPrOverlapResult(
                (),
                (
                    f"open pull requests were not checked: the watcher state is unreadable ({why})",
                ),
                0,
            )
        )
    heads = {
        k: str((rec.get("facts") or {}).get("head_sha") or "") for k, rec in prs.items()
    }
    # only a head the brief continues is judged: one it cites or supersedes is read or replaced, never continued (OMN-26869)
    only_read = {*subject.cites, *subject.supersedes}
    retired.extend(
        retired_head_problems(
            dict.fromkeys(
                (*subject.continues, *(k for k in subject.named if k not in only_read))
            ),
            heads,
            prose,
            grep,
            grep_lanes,
        )
    )
    open_prs = open_prs_in_state(prs, repo.group(1))
    absent = [
        k
        for k in subject.continues
        if k not in {pr.key for pr in open_prs if pr.state == "OPEN"}
    ]  # the handler reads no holder for a PR it does not list
    holders = {
        pr.key: held
        for pr in open_prs
        if (
            pr.key in subject.continues
            or pr.key in subject.named
            or (ticket and _ticket_hit(ticket, pr))
        )
        and (
            held := open_pr_holders(
                pr.key,
                pr.head_ref,
                pr.title,
                claim_text,
                grep,
                as_of,
                read_ticket,
                grep_lanes,
            )
        )
    }
    request = ModelOpenPrOverlapRequest(
        repo.group(1), subject, False, open_prs, age, overlay, holders, claim_prs
    )
    result = HandlerOpenPrOverlap.judge(request)
    if not result.refusals or not ticket:
        return judged(result, absent)
    if not (
        ((read_ticket(ticket) or {}).get("children") or {}).get("nodes")
    ):  # the live-CLAIM check's umbrella rule
        return judged(result, absent)
    return judged(
        HandlerOpenPrOverlap.judge(
            ModelOpenPrOverlapRequest(
                request.repo,
                request.subject,
                True,
                request.prs,
                age,
                overlay,
                holders,
                claim_prs,
            )
        ),
        absent,
    )


def cover_problems(
    ticket: str | None,
    claim_text: str,
    prose: str,
    reader_script: Path,
    grep: Callable[[str], tuple[int, str, str]],
    as_of: str | None,
    read_ticket: Callable[[str], dict[str, Any] | None],
    grep_lanes: Callable[[list[str]], tuple[int, str, str]] | None = None,
    derived: list[str] | None = None,
    warnings: list[str] | None = None,
    overlay: ModelOpenPrOverlay | None = None,
) -> list[str]:
    """Why a brief's change is already covered (OMN-23897): another lane's live CLAIM holds its ticket
    (``live_claim_problems``) or an open or draft pull request covers it (``open_pr_check``). The warnings of the check, and
    for a brief marked ``kind: analysis`` every finding of both (OMN-27766), are appended to ``warnings`` for the caller to
    print as ``WARN`` lines, so a PASS never hides that the open pull requests were not checked."""
    found = open_pr_check(
        prose,
        ticket,
        claim_text,
        read_ticket,
        reader_script,
        overlay,
        grep=grep,
        as_of=as_of,
        grep_lanes=grep_lanes,
    )
    sink = warnings if warnings is not None else []
    sink.extend(found.warnings)
    if derived is not None:
        derived.extend(found.derived)  # the caller writes the cells into the brief
    sink.extend(
        f"OWN {key} is continued by this lane (continues-pr=); no other live lane holds it"
        for key in found.own
    )
    holders = live_claim_problems(
        ticket, claim_text, grep, as_of, read_ticket, grep_lanes
    )
    if brief_is_analysis(prose):
        sink.extend(f"analysis brief, not refused: {h}" for h in holders)
        return list(found.refusals)
    return holders + list(found.refusals)
