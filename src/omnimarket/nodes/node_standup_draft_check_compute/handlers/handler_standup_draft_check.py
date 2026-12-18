# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deterministic checks for plain-language Slack standup drafts.

The rules of the standup draft gate: the Milestone paragraph first, no sprint names, no missed past goals, no component a
non-engineer cannot place, groups of work only from the milestone's own work, the M4 sentence from the scheduled runs only,
Still blocked read live (OMN-26999).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from omnimarket.handlers.standup_p0 import blocker_findings, item_findings
from omnimarket.nodes.node_standup_draft_check_compute.models import (
    ModelStandupDraftCheckRequest,
    ModelStandupDraftCheckResult,
    ModelStandupFinding,
)

# OMN-26999: 200 words, not 170: every report now opens with the Milestone paragraph.
MAX_WORDS, MAX_LINKS, MAX_REFS = 200, 3, 2
# Zero groups is a report of a day when nothing moved on the milestone; at most five when a lot did.
MAX_THEMES, MAX_THEME_WORDS, MAX_THEME_SENTENCES = 5, 40, 2
# Internal wording a non-technical reader cannot use (whole words, any case).
JARGON_WORDS = (
    "pytest",
    "ledger",
    "guard",
    "guards",
    "CI",
    "flake",
    "flaky",
    "crash-loop",
    "crashloop",
    "restart count",
    "lane",
    "lanes",
    "controller",
    "orchestrator",
    "hook",
    "hooks",
    "PR",
    "PRs",
    "pull request",
    "pull requests",
    "commit",
    "commits",
    "branch",
    "branches",
    "repo",
    "repos",
    "repository",
    "repositories",
    "merge",
    "merged",
    "merges",
    "merging",
    "rebase",
    "worktree",
    "runner",
    "runners",
    "daemon",
    "pipeline",
    "kafka",
    "redpanda",
    "broker",
    "DLQ",
    "ulimit",
    "SHA",
    "schema",
    "payload",
    "endpoint",
    # OMN-26999: component names a non-engineer cannot place.
    "tool server",
    "tool servers",
    "delegation tools",
    "delegation tool",
    "protocol",
    "protocols",
    "MCP",
    "dependency",
    "dependencies",
    "overlay",
    "manifest",
    "manifests",
    "kubernetes",
    "k8s",
    *["docker"],
    "container",
    "containers",
    "webhook",
    "webhooks",
    "helm",
    "terraform",
)
PREAMBLE_OPENERS = (
    "today i ",
    "today i'",
    "today we ",
    "my status",
    "status for",
    "status update",
    "status:",
    "update:",
    "updates:",
    "daily status",
    "standup:",
    "standup update",
    "standup for",
    "stand-up:",
    "yesterday i ",
    "yesterday i'",
    "this week i",
    "last 24",
    "quick update",
    "here is",
    "here's",
    "here are",
    "summary",
    "good morning",
    "good afternoon",
    "hi ",
    "hello",
    "i worked",
    "i spent",
    "i have been",
    "i've been",
    "worked on",
    "spent ",
    "continued ",
    "continuing ",
)
LINK_RE = re.compile(
    r"<(?P<slack_url>https?://[^\s>|]+)(?:\|(?P<slack_label>[^>]*))?>"
    r"|\[(?P<md_label>[^\]\n]*)\]\((?P<md_url>[^\s)]+)\)"
    r"|(?P<bare_url>https?://[^\s<>]+)"
)
MENTION_RE = re.compile(r"<[@#][^>]+>")
TICKET_RE = re.compile(r"\b[A-Z]{2,6}-\d+\b")
PR_RE = re.compile(r"(?<![\w.-])[\w.-]*#(\d+)\b|/(?:pull|issues)/(\d+)\b")
LIST_RE = re.compile(r"^\s*(?:>\s*)?(?:[-*+]\s|[•◦" "\u2013" r"—]|\d+[.)]\s)")
LEADING_RE = re.compile(r"^[\s`*_~>+\-•◦" "\u2013" r"—]+")
THEME_RE = re.compile(
    r"^\s*(?:[•-]\s+)?\*(?P<label>[^*\n:]{2,40}?):?\*:?\s+(?P<body>\S.*)$"
)
COUNT_RE = re.compile(
    r"\b\d[\d,]*\s+(?:[A-Za-z-]+\s+)?(?:changes?|fixes|updates|improvements)\b"
)
# Shapes of code and internal ids: a criterion id, a code mark, a file name, snake_case, a flag.
CODE_SHAPES = (
    ("criterion id", re.compile(r"\b[Cc]\d{1,3}\b")),
    ("code mark", re.compile(r"`")),
    ("file name", re.compile(r"\b[\w-]+\.(?:py|yaml|yml|json|sh|md|js|toml)\b")),
    ("identifier", re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")),
    ("command flag", re.compile(r"(?<!\w)--[a-z][\w-]+")),
)
COUNT_NUMBER_RE = re.compile(
    r"\b(\d[\d,]*)\s+(?:[A-Za-z-]+\s+)?(?:changes?|fixes|updates|improvements)\b"
)
MONTHS = "Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec"
DATE_RE = (
    r"(?:\d{4}-\d{2}-\d{2}"
    rf"|(?:{MONTHS})[a-z]*\.? \d{{1,2}}(?:, \d{{4}})?"
    rf"|\d{{1,2}} (?:{MONTHS})[a-z]*(?:,? \d{{4}})?)"
)
MILESTONE_RE = re.compile(r"^\s*[*_]*Milestone:[*_]*\s+\S", re.IGNORECASE)
P0_RE = re.compile(r"^\s*[*_]*P0:[*_]*\s+\S", re.IGNORECASE)
# A date said as when ("by", "on", "target", "expected", "ready", "working", "date"). A date is never required (RULING
# 2026-12-06T21:01:36Z, amended); one that is stated must be the recorded one and not past.
WHEN_DATE_RE = re.compile(
    rf"\b(?:by|on|date|due|target|expected|ready|working)\b[^.\n]{{0,24}}?\b({DATE_RE})",
    re.IGNORECASE,
)
SPRINT_RE = re.compile(
    r"\bsprints?\b|\bcustomer[- ]ready\b|\bzero to cloud\b|\bbeta ship\b|\bpost-beta hardening\b|\bm4 local beta\b",
    re.IGNORECASE,
)
MISSED = r"(?:missed|miss|not (?:been )?met|wasn'?t met|was not met|did not meet|didn'?t meet|fell short|slipped|failed to meet|behind)"
GOAL = r"(?:goal|deadline|commitment|target)"
MISSED_GOAL_RE = re.compile(
    rf"\b{GOAL}\b[^.\n]{{0,40}}?\b{MISSED}\b|\b{MISSED}\b[^.\n]{{0,40}}?\b{GOAL}\b",
    re.IGNORECASE,
)
GOAL_DATE_RE = re.compile(
    rf"\bgoal\b[^.\n]{{0,30}}?\b(?P<after>{DATE_RE})|\b(?P<before>{DATE_RE})\b[^.\n]{{0,30}}?\bgoal\b",
    re.IGNORECASE,
)
STATE_WORKS = re.compile(r"\bworks\b|\bis working\b|\bare working\b", re.IGNORECASE)
STATE_FAILS = re.compile(
    r"does not work yet|not working yet|is not working|do(?:es)? not work",
    re.IGNORECASE,
)
STATE_UNREAD = re.compile(r"cannot be read|could not be read|unread", re.IGNORECASE)
ACTION_RE = re.compile(
    r"\b(?:being|is being|are being|working on|fixing|building|in review|in progress|waiting|needs?|next)\b",
    re.IGNORECASE,
)
# Product and place words that are capitalised mid-sentence but are not people.
NOT_A_PERSON = frozenset(
    [
        "Claude",
        "Code",
        "Slack",
        "Linear",
        "GitHub",
        "OmniNode",
        "Omninode",
        "Cloud",
        "Dev",
        "Mac",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "May",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Oct",
        "Nov",
        "Dec",
        "January",
        "February",
        "March",
        "April",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
        "Milestone",
        "Still",
        "Nothing",
        "The",
        "This",
        "That",
        "These",
        "Those",
        "Dashboard",
        "Gateway",
    ]
)
PERSON_CONTEXT_RE = re.compile(
    r"(?:\b(?:from|by|ask|asks|asked|tell|tells|waiting on|waiting for|needs|give|gives|owner is)\s+(?P<before>[A-Z][a-z]{2,})\b)"
    r"|(?:(?<=[a-z,;]\s)(?P<after>[A-Z][a-z]{2,})\s+(?:can|must|needs?|should|will|has to|is waiting)\b)"
)
PR_URL_RE = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)")
M4_LINE_RE = re.compile(r"^\s*[*_]*M4 delegation:[*_]*\s*(.*)$", re.IGNORECASE)
M4_BOARD_RE = re.compile(
    r"\bboard\b|\bbuild tasks?\b|\btickets?\b|\bcleared\b|\bcriteria\b", re.IGNORECASE
)
NOT_GROUPS = ("still blocked", "m4 delegation", "milestone")


@dataclass(frozen=True)
class Finding:
    """A named rule violation and its repair instruction."""

    rule: str
    message: str


@dataclass(frozen=True)
class CheckResult:
    """All metrics and ordered findings for one draft."""

    ok: bool
    words: int
    themes: int
    links: int
    refs: int
    findings: list[Finding]


def _link_parts(match: re.Match[str]) -> tuple[str, str, str]:
    if match.group("slack_url") is not None:
        label = match.group("slack_label")
        return label if label is not None else "link", match["slack_url"], ""
    if match.group("md_url") is not None:
        return match["md_label"], match["md_url"], ""
    raw = match["bare_url"]
    url = raw.rstrip(".,!?;:)")
    return "link", url, raw[len(url) :]


def visible_text(text: str) -> str:
    """Replace links and mentions and strip token-edge markup; nonwords vanish."""
    text = MENTION_RE.sub("mention", text)
    text = LINK_RE.sub(lambda m: _link_parts(m)[0] + _link_parts(m)[2], text)
    return re.sub(
        r"\S+",
        lambda m: m[0].strip("-•◦\u2013—`*_~>") if re.search(r"\w", m[0]) else "",
        text,
    )


def _refs(text: str) -> int:
    shown = (
        visible_text(text)
        + " "
        + " ".join(m[1] for m in map(_link_parts, LINK_RE.finditer(text)))
    )
    tickets = set(TICKET_RE.findall(shown))
    return len(tickets) + len({a or b for a, b in PR_RE.findall(shown)})


def _still_blocked_index(lines: list[str]) -> int | None:
    for index in range(len(lines) - 1, -1, -1):
        if LEADING_RE.sub("", lines[index]).casefold().startswith("still blocked:"):
            return index if all(line.strip() for line in lines[index:]) else None
    return None


def _first_sentence(visible: str) -> str:
    return re.split(r"[.!?](?=\s|$)|\n", LEADING_RE.sub("", visible), maxsplit=1)[0]


def jargon_found(text: str) -> list[str]:
    """Every internal word, id shape or code mark in the draft, in reading order."""
    visible, found = visible_text(text), []
    for term in JARGON_WORDS:
        pattern = re.escape(term).replace(r"\ ", r"\s+").replace(r"\-", "[- ]")
        if match := re.search(rf"(?<![\w-]){pattern}(?![\w-])", visible, re.IGNORECASE):
            found.append((match.start(), term))
    for label, regex in CODE_SHAPES:
        if match := regex.search(
            text if label in ("code mark", "command flag") else visible
        ):
            found.append((match.start(), f"{label} {match.group(0)!r}"))
    return [term for _, term in sorted(found)]


def _to_date(text: str, today: date | None) -> date | None:
    """A date as the draft writes it (2026-12-10, Dec 10, 10 Dec); a missing year is today's, and unknown without today."""
    iso = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        try:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        except ValueError:
            return None
    named = re.fullmatch(
        rf"({MONTHS})[a-z]*\.? (\d{{1,2}})(?:, (\d{{4}}))?", text, re.IGNORECASE
    ) or re.fullmatch(
        rf"(\d{{1,2}}) ({MONTHS})[a-z]*(?:,? (\d{{4}}))?", text, re.IGNORECASE
    )
    if named is None:
        return None
    first, second, year = named.groups()
    month, day = (first, second) if first.isalpha() else (second, first)
    if year is None and today is None:
        return None
    try:
        number = (
            list(map(str.casefold, MONTHS.split("|"))).index(month[:3].casefold()) + 1
        )
        return date(
            int(year) if year else (today.year if today else 0), number, int(day)
        )
    except ValueError:
        return None


def milestone_block(lines: list[str]) -> tuple[int | None, str]:
    """The line number and text of the Milestone paragraph: its first line to the next blank line."""
    for index, line in enumerate(lines):
        if MILESTONE_RE.match(line):
            block = []
            for follow in lines[index:]:
                if not follow.strip():
                    break
                block.append(follow)
            return index + 1, "\n".join(block)
    return None, ""


def p0_block(lines: list[str]) -> tuple[int | None, int, str]:
    """(line number, index after the paragraph, text) of the P0 paragraph: its first line to the next blank line."""
    for index, line in enumerate(lines):
        if P0_RE.match(line):
            end = index
            while end < len(lines) and lines[end].strip():
                end += 1
            return index + 1, end, "\n".join(lines[index:end])
    return None, 0, ""


def lead_line(lines: list[str], first_n: int, facts: Any) -> int:
    """The line the Milestone paragraph must start at: first, or straight after the P0 paragraph when the facts carry a P0 list."""
    p0 = facts.get("p0") if isinstance(facts, dict) else None
    if not isinstance(p0, dict) or not p0.get("configured"):
        return first_n
    at, end, _ = p0_block(lines)
    if at is None:
        return first_n
    while end < len(lines) and not lines[end].strip():
        end += 1
    return end + 1


def p0_findings(
    lines: list[str], first_n: int, blocked_at: int | None, facts: Any
) -> list[tuple[bool, str, str]]:
    """The P0 list the people decided leads the report, each item with its live state, and no other blocker is named.

    RULING 2026-12-17T15:49:29Z. Facts with no ``p0`` section (an older fact sheet) are judged by the older rules only.
    """
    p0 = facts.get("p0") if isinstance(facts, dict) else None
    if not isinstance(p0, dict):
        return []
    if not p0.get("configured"):
        return [
            (
                True,
                "p0-setting",
                f"the P0 list is missing ({p0.get('problem', 'no reason given')}); people decide what is P0, so declare p0_items in the "
                "standup_milestone setting before any report names a blocker",
            )
        ]
    at, _, block = p0_block(lines)
    shown = visible_text(block)
    out: list[tuple[bool, str, str]] = [
        (
            at is None,
            "p0-line",
            "no 'P0: ...' paragraph; every report leads with the P0 list the people decided, each item with its live state",
        ),
        (
            at is not None and at != first_n,
            "p0-first",
            f"the P0 paragraph is at line {at}, but it must be the first thing in the report",
        ),
    ]
    if at is not None:
        out += [(True, rule, message) for rule, message in item_findings(shown, p0)]
    outside = [
        line
        for n, line in enumerate(lines, 1)
        if (at is None or not (at <= n < at + len(block.splitlines())))
        and (blocked_at is None or n <= blocked_at)
    ]
    stated = (
        re.sub(
            r"^\W*still blocked:\s*",
            "",
            visible_text("\n".join(lines[blocked_at:])),
            flags=re.IGNORECASE,
        )
        if blocked_at is not None
        else ""
    )
    found = blocker_findings(
        visible_text("\n".join(outside)), p0, every_sentence=False
    ) + blocker_findings(stated, p0, every_sentence=True)
    out += [(True, rule, message) for rule, message in found]
    return out


def milestone_findings(
    lines: list[str], first_n: int, facts: Any, today: date | None
) -> list[tuple[bool, str, str]]:
    """The lead of every report: the milestone line, its state and name. A date is optional; one stated must be true."""
    at, block = milestone_block(lines)
    shown = visible_text(block)
    current = facts.get("current_milestone") if isinstance(facts, dict) else None
    dates = [(m[1], _to_date(m[1], today)) for m in WHEN_DATE_RE.finditer(shown)]
    out: list[tuple[bool, str, str]] = [
        (
            at is None,
            "milestone-line",
            "no 'Milestone: <name> ...' paragraph; every report opens with whether the milestone we are working toward works",
        ),
        (
            at is not None and at != first_n,
            "milestone-first",
            f"the Milestone paragraph is at line {at}, but it must be the first thing in the report"
            + (
                " (after the P0 paragraph when the facts carry one)"
                if isinstance(facts, dict) and "p0" in facts
                else ""
            ),
        ),
        (
            at is not None
            and today is not None
            and any(d is not None and d < today for _, d in dates),
            "milestone-past-date",
            "a date that has already passed cannot be when the milestone will work; leave the date out",
        ),
    ]
    if at is not None and isinstance(current, dict) and dates:
        recorded = str((current.get("date") or {}).get("value") or "")
        want = _to_date(recorded, today) if recorded else None
        out.append(
            (
                want is None or any(d != want for _, d in dates),
                "milestone-date",
                f"the recorded date is {recorded}; the Milestone paragraph states another, so leave the date out or state that one"
                if recorded
                else "no date is recorded for this milestone, so a date in the report is a guess; leave it out",
            )
        )
    if isinstance(facts, dict):
        if not isinstance(current, dict):
            out.append(
                (
                    True,
                    "milestone-setting",
                    "the facts sheet has no current_milestone section; rebuild it with standup_facts.py",
                )
            )
        elif not current.get("configured"):
            out.append(
                (
                    True,
                    "milestone-setting",
                    f"the milestone setting is missing or names no checks ({current.get('problem', 'no reason given')}); "
                    "declare it in the standup_milestone overlay before any report",
                )
            )
        elif at is not None:
            name = str(current.get("name") or "")
            overall = current.get("overall")
            out.append(
                (
                    name.casefold() not in shown.casefold(),
                    "milestone-name",
                    f"the Milestone paragraph must name the milestone: {name!r}",
                )
            )
            failing = bool(STATE_FAILS.search(shown))
            wrong = {
                "works": failing or not STATE_WORKS.search(shown),
                "fails": not failing,
                "unread": not STATE_UNREAD.search(shown),
            }.get(str(overall), False)
            say = {
                "works": "'works'",
                "fails": "'does not work yet'",
                "unread": "'cannot be read'",
            }.get(str(overall), "its state")
            out.append(
                (
                    wrong,
                    "milestone-state",
                    f"the facts read the milestone as {overall}; the Milestone paragraph must say {say}",
                )
            )
    return out


def group_findings(
    themes: list[tuple[int, re.Match[str]]], facts: Any
) -> list[tuple[bool, str, str]]:
    """Groups of work come only from the milestone's own work: no group counts more changes than are linked to it."""
    if not isinstance(facts, dict) or not themes:
        return []
    work = facts.get("milestone_work")
    linked = (
        work.get("linked_changes")
        if isinstance(work, dict) and work.get("read")
        else None
    )
    if not isinstance(linked, int):
        why = (
            work.get("error")
            if isinstance(work, dict)
            else "the facts sheet has no milestone_work section"
        )
        return [
            (
                True,
                "group-linked",
                f"groups need the count of merged changes linked to the milestone, which the facts do not carry ({why or 'unread'}); "
                "write no groups, or rebuild the facts with standup_facts.py",
            )
        ]
    out: list[tuple[bool, str, str]] = [
        (
            linked == 0,
            "group-linked",
            "the facts list no merged change under the milestone's blocking work, so there are no groups to report; "
            "the Milestone paragraph carries the report (factory work is not the beta)",
        )
    ]
    for n, m in themes:
        said = COUNT_NUMBER_RE.search(visible_text(m["body"]))
        count = int(said[1].replace(",", "")) if said else 0
        out.append(
            (
                linked > 0 and count > linked,
                "group-linked",
                f"line {n} ('{m['label']}') counts {count} changes but only {linked} merged changes are linked to the milestone's blocking work",
            )
        )
    return out


def m4_findings(lines: list[str], facts: Any) -> list[tuple[bool, str, str]]:
    """The M4 delegation sentence quotes the scheduled runs' count and its time, never the board's (OMN-26999)."""
    line = next((m for m in map(M4_LINE_RE.match, lines) if m), None)
    if line is None or re.search(r"\bunread\b", line[1], re.IGNORECASE):
        return []
    body = visible_text(line[1])
    out = [
        (
            bool(M4_BOARD_RE.search(body)),
            "m4-board",
            "the M4 sentence quotes only the scheduled runs' count; no board, ticket or build-task counts",
        ),
        (
            not re.search(r"\b\d{1,2}:\d{2}\b", body),
            "m4-time",
            "the M4 sentence must give the time of the newest scheduled run (for example 14:00 UTC)",
        ),
    ]
    m4 = facts.get("m4_delegation") if isinstance(facts, dict) else None
    if isinstance(m4, dict) and m4.get("proofs_total"):
        said = re.search(r"\b(\d+) of (\d+)\b", body)
        want = (m4["proofs_green"], m4["proofs_total"])
        out.append(
            (
                said is None or (int(said[1]), int(said[2])) != want,
                "m4-count",
                f"the scheduled runs read {want[0]} of {want[1]}; the M4 sentence must quote exactly that",
            )
        )
    return out


def blocked_findings(
    lines: list[str], blocked_at: int | None, facts: Any
) -> list[tuple[bool, str, str]]:
    """Still blocked names only what a live reading shows is blocking, and a person only when a reading names them."""
    if blocked_at is None:
        return []
    paragraph = "\n".join(lines[blocked_at:])
    shown = re.sub(
        r"^\W*still blocked:\s*", "", visible_text(paragraph), flags=re.IGNORECASE
    )
    named = {
        str(person).casefold()
        for blocker in (facts.get("blockers") if isinstance(facts, dict) else None)
        or []
        for person in blocker.get("named_people", [])
    }
    people = sorted(
        {
            (m["before"] or m["after"])
            for m in PERSON_CONTEXT_RE.finditer(shown)
            if (m["before"] or m["after"]) not in NOT_A_PERSON
        }
    )
    stray = [p for p in people if not any(p.casefold() in n for n in named)]
    out = [
        (
            bool(stray),
            "blocked-person",
            f"Still blocked names {', '.join(stray)}; name a person only when a live reading names them (a requested reviewer), otherwise say what is needed",
        )
    ]
    if isinstance(facts, dict):
        readings = {
            (b["repo"].split("/")[-1], int(b["number"])): b
            for b in facts.get("blockers") or []
        }
        for owner_repo_number in PR_URL_RE.finditer(paragraph):
            repo, number = owner_repo_number[2], int(owner_repo_number[3])
            reading = readings.get((repo, number))
            out.append(
                (
                    reading is None,
                    "blocked-unread",
                    f"Still blocked names {repo}#{number} but no live reading of it is in the facts; run standup_facts.py --pr {repo}#{number}",
                )
            )
            out.append(
                (
                    reading is not None and not reading["blocking"],
                    "blocked-not-blocking",
                    f"Still blocked names {repo}#{number} but its live reading says: {reading['reason'] if reading else ''}",
                )
            )
    return out


def sprint_and_goal_findings(
    visible: str, today: date | None
) -> list[tuple[bool, str, str]]:
    """No sprint name, no missed goal and no past goal date: everybody knows, say what works instead."""
    sprint = SPRINT_RE.search(visible)
    missed = MISSED_GOAL_RE.search(visible)
    past = next(
        (
            m
            for m in GOAL_DATE_RE.finditer(visible)
            if today is None
            or (
                (d := _to_date(m["after"] or m["before"], today)) is not None
                and d < today
            )
        ),
        None,
    )
    goal = missed or past
    return [
        (
            sprint is not None,
            "sprint",
            f"a sprint name or planning label ({sprint[0] if sprint else ''!r}) means nothing to this reader; say what people can do",
        ),
        (
            goal is not None,
            "past-goal",
            f"a missed past goal or a past goal date ({goal[0] if goal else ''!r}); everybody knows it, say what works and what is being done instead",
        ),
    ]


def check(text: str, facts: Any = None, today: date | None = None) -> CheckResult:
    """Check every rule in order; a failing draft is rewritten, never shown.

    ``today`` is the caller's date, so the rules read no clock; with none, no date is judged past."""
    visible, lines = visible_text(text), text.splitlines()
    links = [_link_parts(m) for m in LINK_RE.finditer(text)]
    words, refs, found = len(visible.split()), _refs(text), jargon_found(text)
    themes = [
        (n, m)
        for n, line in enumerate(lines, 1)
        if (m := THEME_RE.match(line))
        and not m["label"].casefold().startswith(NOT_GROUPS)
    ]
    blocked_at = _still_blocked_index(lines)
    first, first_n = (
        _first_sentence(visible),
        next((n for n, x in enumerate(lines, 1) if x.strip()), 0),
    )
    opener = next((o for o in PREAMBLE_OPENERS if first.casefold().startswith(o)), None)
    opener = (
        "still blocked:" if first.casefold().startswith("still blocked:") else opener
    )
    out: list[tuple[bool, str, str]] = [
        (
            words > MAX_WORDS,
            "words",
            f"{words} words, limit {MAX_WORDS}; cut the least consequential sentence",
        ),
        (
            not first.strip() or opener is not None,
            "first-sentence",
            (
                f"first sentence starts with preamble {opener!r}"
                if opener
                else "first sentence is empty"
            )
            + "; lead with a claim of change",
        ),
        (
            bool(themes) and themes[0][0] == first_n,
            "headline",
            "the message opens with a themed line; open with one plain headline sentence",
        ),
        (
            blocked_at is None,
            "still-blocked",
            "final paragraph must start with 'Still blocked:'; name what is blocked and who must act, or none",
        ),
        (
            len(themes) > MAX_THEMES,
            "themes",
            f"{len(themes)} grouped themes, at most {MAX_THEMES} (none when nothing moved on the milestone); group the work by what it gives "
            "people as '*Label:* one outcome sentence (about N changes).'",
        ),
    ]
    out += p0_findings(lines, first_n, blocked_at, facts)
    out += milestone_findings(lines, lead_line(lines, first_n, facts), facts, today)
    out += sprint_and_goal_findings(visible, today)
    out += m4_findings(lines, facts)
    for n, m in themes:
        shown = visible_text(m["body"])
        sentences = len(
            [
                s
                for s in re.split(
                    r"(?<=[.!?])\s+", re.sub(r"\([^)]*\)", "", shown).strip()
                )
                if s
            ]
        )
        out.append(
            (
                COUNT_RE.search(shown) is None,
                "theme-count",
                f"line {n} ('{m['label']}') has no rough count; end it with one such as 'about 12 changes'",
            )
        )
        out.append(
            (
                len(shown.split()) > MAX_THEME_WORDS or sentences > MAX_THEME_SENTENCES,
                "theme-long",
                f"line {n} ('{m['label']}') runs past one outcome sentence and a count",
            )
        )
    out += group_findings(themes, facts)
    out.append(
        (
            bool(found),
            "jargon",
            "internal wording a non-technical reader cannot use: "
            + ", ".join(found)
            + "; say what the work does for people instead",
        )
    )
    for n, line in enumerate(lines, 1):
        listed = TICKET_RE.search(line) or PR_RE.search(line) or "linear.app/" in line
        out.append(
            (
                bool(LIST_RE.match(line) and listed),
                "ref-list",
                f"line {n} is a list of ticket or PR references; write a sentence and name one only if someone must act",
            )
        )
    body_refs = _refs("\n".join(lines[:blocked_at])) if blocked_at is not None else refs
    out += [
        (len(links) > MAX_LINKS, "links", f"{len(links)} links, limit {MAX_LINKS}"),
        (
            body_refs > 0,
            "refs-in-body",
            f"{body_refs} ticket or PR references above 'Still blocked:'; name one only in the final paragraph",
        ),
        (
            refs > MAX_REFS,
            "refs",
            f"{refs} ticket or PR references, limit {MAX_REFS}; Linear holds the rest",
        ),
    ]
    out += blocked_findings(lines, blocked_at, facts)
    findings = [Finding(rule, message) for hit, rule, message in out if hit]
    return CheckResult(not findings, words, len(themes), len(links), refs, findings)


def _content_words(description: str) -> set[str]:
    return set(re.findall(r"[a-z]{5,}", description.casefold()))


def milestone_warnings(text: str, facts: object) -> list[str]:
    """Warn about transitions named by no criterion id, probe name or half the description's words."""
    milestone = facts.get("milestone") if isinstance(facts, dict) else None
    transitions = milestone.get("transitions") if isinstance(milestone, dict) else None
    warnings = []
    for item in transitions if isinstance(transitions, list) else []:
        crit, probe, desc = (
            item.get(k, "") if isinstance(item, dict) else ""
            for k in ("criterion", "probe", "description")
        )
        if (
            not isinstance(crit, str)
            or not isinstance(probe, str)
            or not (crit or probe)
        ):
            continue
        wanted = _content_words(desc) if isinstance(desc, str) else set()
        if (
            (crit and re.search(rf"\b{re.escape(crit)}\b", text))
            or (probe and probe.casefold() in text.casefold())
            or (wanted and len(wanted & _content_words(text)) * 2 >= len(wanted))
        ):
            continue
        warnings.append(
            f"STANDUP-CHECK WARN milestone transition absent from draft: {crit or probe}"
        )
    return warnings


def milestone_path_warnings(text: str, facts: object) -> list[str]:
    """Warn about a step of the milestone path the draft never names, a failing milestone with nothing said about what is
    being done, and no groups on a day when milestone work merged."""
    warnings: list[str] = []
    current = facts.get("current_milestone") if isinstance(facts, dict) else None
    if isinstance(current, dict):
        for step in current.get("steps") or []:
            if step.get("state") == "works":
                continue
            wanted = _content_words(str(step.get("name", "")))
            if wanted and len(wanted & _content_words(text)) * 2 < len(wanted):
                warnings.append(
                    f"STANDUP-CHECK WARN milestone step absent from draft: {step.get('name')} ({step.get('state')})"
                )
        _, block = milestone_block(text.splitlines())
        if (
            current.get("overall") in ("fails", "unread")
            and block
            and not ACTION_RE.search(block)
        ):
            warnings.append(
                "STANDUP-CHECK WARN the Milestone paragraph says what does not work but nothing about what is being done about it"
            )
    work = facts.get("milestone_work") if isinstance(facts, dict) else None
    has_groups = any(
        (m := THEME_RE.match(line)) and not m["label"].casefold().startswith(NOT_GROUPS)
        for line in text.splitlines()
    )
    linked = work.get("linked_changes") if isinstance(work, dict) else None
    if isinstance(linked, int) and linked and not has_groups:
        warnings.append(
            "STANDUP-CHECK WARN no groups of work, but the facts list merged changes under the milestone's blocking work"
        )
    return warnings


def m4_delegation_warnings(text: str) -> list[str]:
    """Warn when no sentence says where M4 delegation stands."""
    if re.search(r"\bM4\s+delegation\b", visible_text(text), re.IGNORECASE):
        return []
    return ["STANDUP-CHECK WARN no sentence on where M4 delegation stands"]


class HandlerStandupDraftCheck:
    """Stateless, pure draft verdict with ordered advisory warnings."""

    def handle(
        self, request: ModelStandupDraftCheckRequest
    ) -> ModelStandupDraftCheckResult:
        today = date.fromisoformat(request.today) if request.today else None
        warnings = milestone_warnings(request.text, request.facts)
        warnings += milestone_path_warnings(request.text, request.facts)
        warnings += m4_delegation_warnings(request.text)
        result = check(request.text, request.facts, today)
        return ModelStandupDraftCheckResult(
            ok=result.ok,
            words=result.words,
            themes=result.themes,
            links=result.links,
            refs=result.refs,
            findings=tuple(
                ModelStandupFinding(rule=f.rule, message=f.message)
                for f in result.findings
            ),
            warnings=tuple(warnings),
        )
