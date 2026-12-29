# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a lane queue line can be refused for by reading the line alone (OMN-27594).

A line the runner would refuse with exit 3 (an umbrella ticket with no ``Umbrella evidence:`` line, a local report path,
a ``continues-pr=`` the pr cell does not carry) is refused when it is loaded, so it never takes one of the fill's slots.
``parse_line`` runs this on every read, so a line already in the store is refused by the plan step's malformed-line path.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from itertools import dropwhile, takewhile
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.rules_frozen_repo import frozen_destination
from omnimarket.models.model_brief_prerequisites import (
    ModelBriefPrerequisitesRequest,
)
from omnimarket.models.model_repo_commit_checks import (
    ModelRepoCommitChecksRequest,
)
from omnimarket.models.model_ticket_io import CRITERION_LINE_RE
from omnimarket.models.model_umbrella_ticket import (
    ModelUmbrellaTicketRequest,
)
from omnimarket.nodes.node_brief_prerequisites_compute.container.container_brief_prerequisites_compute import (
    create_handler_brief_prerequisites,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    contract_delivers,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import doubled_labels
from omnimarket.nodes.node_floor_simple_effect.handlers.sources import read_admissions
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    FENCES as _FENCE,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    second_lane_prs,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    unfenced as _unfenced,
)
from omnimarket.nodes.node_repo_commit_checks_compute.container.container_repo_commit_checks_compute import (
    create_handler_repo_commit_checks,
)
from omnimarket.nodes.node_umbrella_ticket_compute.container.container_umbrella_ticket_compute import (
    create_handler_umbrella_ticket,
    read_umbrella_tickets,
)
from omnimarket.occ_contract_pin import canonical_ac_label, item_text

LAB_INPUT_FIX = "inline the content into the brief or the ticket comment, or run the line where it exists"
_CONTINUES = re.compile(r"continues-pr=([\w.-]+#\d+)")
_PR_CELL = re.compile(r"[\w.-]+#\d+")
#: The runner's lane-kind rule 3 lifts: an open-ended lane, or an escalation cell (``lane_kind_rules.json``).
_LANE_KIND_OPEN = re.compile(r"^[ \t]*Lane kind:[ \t]*open-ended[ \t]*$", re.MULTILINE)
_ESCALATION_CELL = re.compile(
    r"(?:^|[ |`])escalation_reason=(?:complexity:B[4-9]|sonnet-failed:[A-Za-z0-9][A-Za-z0-9_.:-]*)(?![\w.:-])",
    re.MULTILINE,
)
_OPUS_REASON = re.compile(r"^[ \t]*Opus reason:[ \t]*(\S.*?)[ \t]*$", re.MULTILINE)
_PLACEHOLDERS = frozenset(
    {"-", "--", ".", "?", "n/a", "na", "nil", "none", "nothing", "tbd"}
)
ADMISSIONS_TAIL_BYTES = 4 * 1024 * 1024
ADMISSIONS_FILE = "admissions.jsonl"
STATE_DIR_ENV = "LANDING_STATE_DIR"
STATE_DIR_FALLBACK = ".local/state/omni/landing"

_DOCKER_DEV_READ = re.compile(
    r"\bdocker[ \t]+(?:logs|exec|inspect)\b[^;|&`\n]*?(?<![\w-])omninode-runtime[\w-]*"
    r"|\breads?\b[^\n]*?\bdev[ -]runtime\b[^\n]*?\bomni-201\b(?:[ \t]+dev[ -]runtime)?",
    re.IGNORECASE,
)

#: Answers why the landing controller keeps a pull request (``repo#n``) out, or "" when it admits it or says nothing.
KeptOut = Callable[[str], str]
#: Open pull requests (``repo#n``) of the operator account on ``(ticket, repo)``; an unreadable snapshot answers none.
OpenChanges = Callable[[str, str], Sequence[str]]
WATCHER_STATE_ENV = "ONEX_PR_WATCHER_STATE"
_NAMES_CHANGE = re.compile(r"(?:continues|supersedes|cites)-pr=([\w.-]+#\d+)")
#: A brief that repairs a live fault in code whose move has not landed names the ticket that moves it.
_PATCH_ONLY = re.compile(r"(?<![\w-])patch-only=(\S*)")
_TICKET = re.compile(r"OMN-\d+")
#: Newest partial reading TERMINAL time of a ticket (None when it has none or its newest reading ended done).
PartialAt = Callable[[str], str | None]
#: ``(repo, base, path)`` to the file's text at ``origin/<base>`` of the canonical clone, or None when it cannot be read.
BaseFileReader = Callable[[str, str, str], str | None]
#: The file by which a repository declares that src-freeze closes it to new code files.
SRC_FREEZE_DECLARATION = "config/migration/destinations.yaml"
#: A test file as a falsifier command names it, its ``::`` selector and leading ``./`` left off.
_TEST_FILE = re.compile(
    r"(?<![\w./-])(?:\./)?((?:[\w.-]+/)*tests/(?:[\w.-]+/)*[\w.-]+\.py)\b"
)
#: Time of the latest dev image roll.
RollAt = Callable[[], str | None]


class ModelFrozenRepo(BaseModel):
    """A repository that takes no new work, as the queue's settings record it: where the work goes and what stays there."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    destination: str = Field(min_length=1)
    #: Paths a line may still change there; one ending in ``/`` covers everything under it.
    stays: tuple[str, ...] = ()


def _docker_dev_read_refusals(brief: str, read_prefix: str) -> list[str]:
    """DEV-RUNTIME-DOCKER for each own line that reads the dev runtime from the retired Docker copy.

    Quoted text, fenced examples and Evidence lines report what was read and order nothing.
    """
    prefix = read_prefix.strip()
    hint = (
        ""
        if prefix
        else " (set dev_runtime_read_prefix in queue-settings to have it named here)"
    )
    fix = (
        "fix: read the dev cluster with "
        f"`{prefix or '<cluster reader> -n <dev namespace>'} logs deploy/omninode-runtime --since=<window>`{hint}"
    )
    out: list[str] = []
    fence: str | None = None
    for number, line in enumerate(brief.splitlines(), 1):
        text = line.strip()
        marker = text[:3]
        if marker in _FENCE:
            fence = None if fence == marker else marker if fence is None else fence
        elif (
            fence is None
            and not text.lstrip("-* ").startswith((">", "Evidence"))
            and (found := _DOCKER_DEV_READ.search(text))
        ):
            out.append(
                f"DEV-RUNTIME-DOCKER: line {number} reads the dev runtime from the Docker dev copy "
                f"({found.group(0)}), which does not run recent merges; {fix}"
            )
    return out


def pass_umbrella_tickets() -> tuple[str, ...]:
    """The umbrella ticket set, read now: a pass reads it once and hands it to every line's intake (OMN-28116).

    It raises as the per-line read does when the settings store does not answer."""
    return read_umbrella_tickets()


def _umbrella_refusals(
    ticket: str,
    text: str,
    environ: Mapping[str, str] | None,
    tickets: Collection[str] | None,
) -> tuple[str, ...]:
    """The umbrella node's refusals of a PR-opening lane on ``ticket`` with ``text``; an unreadable set raises."""
    return (
        create_handler_umbrella_ticket()
        .handle(
            ModelUmbrellaTicketRequest(
                tickets=(ticket,),
                text=text,
                opens_pr=True,
                environ=environ,
                umbrella_tickets=None if tickets is None else tuple(tickets),
            )
        )
        .refusals
    )


def _lifts_rule_3(brief: str) -> bool:
    text = _unfenced(brief)
    reasons = (m.group(1).lower() for m in _OPUS_REASON.finditer(text))
    return bool(
        _LANE_KIND_OPEN.search(text)
        or _ESCALATION_CELL.search(text)
        or any(reason not in _PLACEHOLDERS for reason in reasons)
    )


def controller_kept_out_reader(
    environ: Mapping[str, str], home: Path | None = None
) -> KeptOut:
    """``kept_out(repo#n)`` from the controller's newest admission row per pull request; no readable row refuses nothing."""
    root = environ.get(STATE_DIR_ENV, "").strip()
    path = (
        Path(root) if root else (home or Path.home()) / STATE_DIR_FALLBACK
    ) / ADMISSIONS_FILE
    rows = read_admissions(path, ADMISSIONS_TAIL_BYTES) or {}

    def kept_out(ref: str) -> str:
        row = rows.get(ref)
        if row is None or row.get("event") != "kept_out":
            return ""
        why = " ".join(
            str(
                row.get("reason") or row.get("exclusion") or row.get("via") or ""
            ).split()
        )
        return (
            f"the landing controller recorded it kept out at {row.get('ts', 'an unrecorded time')}"
            + (f" ({why})" if why else "")
        )

    return kept_out


def watcher_open_changes_reader(environ: Mapping[str, str]) -> OpenChanges:
    """``open_changes(ticket, repo)`` from the PR watcher snapshot on this host; no readable snapshot names none."""
    path = environ.get(WATCHER_STATE_ENV, "").strip()
    try:
        state = json.loads(Path(path).read_text()) if path else {}
        operator = str(state.get("operator") or "")
        prs = dict(state.get("prs") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        return lambda _ticket, _repo: ()

    def open_changes(ticket: str, repo: str) -> tuple[str, ...]:
        mark = re.compile(rf"(?<![\w-]){re.escape(ticket)}(?!\d)", re.IGNORECASE)
        found: list[str] = []
        for ref, record in prs.items():
            facts = (record or {}).get("facts") or {}
            if (
                str(facts.get("state") or "").upper() == "OPEN"
                and operator
                and facts.get("author") == operator
                and facts.get("repo") == repo
                and mark.search(f"{facts.get('title', '')} {facts.get('head_ref', '')}")
            ):
                found.append(str(ref))
        return tuple(sorted(found))

    return open_changes


def intake_problems(
    ticket: str,
    pr: str,
    brief: str,
    *,
    model: str = "",
    kept_out: KeptOut | None = None,
    environ: Mapping[str, str] | None = None,
    repo: str = "",
    open_changes: OpenChanges | None = None,
    dev_read_prefix: str = "",
    live_criteria: Collection[str] = (),
    frozen_repos: Mapping[str, ModelFrozenRepo] | None = None,
    base_file: BaseFileReader | None = None,
    umbrella_tickets: Collection[str] | None = None,
) -> tuple[str, ...]:
    """Every refusal of the runner's own checks that the line's cells show."""
    problems: list[str] = []
    if _umbrella_refusals(ticket, "", environ, umbrella_tickets):
        if _umbrella_refusals(ticket, _unfenced(brief), environ, umbrella_tickets):
            problems.append(
                f"umbrella ticket {ticket} cannot identify a lane's pull request, and the runner refuses it; "
                "fix: name a child ticket of it in the ticket cell, or carry an `Umbrella evidence: <reason>` line "
                "in the brief"
            )
        if "opus" not in model.lower() and not _lifts_rule_3(brief):
            problems.append(
                f"lane-kind rule 3: a Sonnet lane on umbrella ticket {ticket} is refused by the runner, evidence line or not; "
                "fix: add a `Lane kind: open-ended` line or an `escalation_reason=complexity:B4` cell, or name a child "
                "ticket of it in the ticket cell"
            )
    try:
        create_handler_brief_prerequisites().handle(
            ModelBriefPrerequisitesRequest(brief=brief, pinned_host=None)
        )
    except ValueError as exc:
        problems.append(f"LAB-INPUT-MISSING {exc}; fix: {LAB_INPUT_FIX}")
    problems.extend(
        f"the brief declares continues-pr={declared} but the pr cell is {pr}; fix: put {declared} in the pr cell, "
        "so the runner writes the pr= cell of the CLAIM"
        for declared in dict.fromkeys(_CONTINUES.findall(_unfenced(brief)))
        if declared != pr
    )
    problems.extend(
        f"the brief declares second-lane-pr={declared} but the pr cell is {pr}; fix: put {declared} in the pr cell, "
        "so the runner writes the pr= cell of the CLAIM, by which the next second lane of it is held"
        for declared in second_lane_prs(_unfenced(brief))
        if declared != pr
    )
    if kept_out is not None and _PR_CELL.fullmatch(pr) and (why := kept_out(pr)):
        problems.append(
            f"the pr cell {pr} is a change the landing controller keeps out, and the runner refuses a worker on it: {why}; "
            "fix: name a change the controller admits, or put `-` in the pr cell"
        )
    problems.extend(_criteria_fit_refusals(ticket, brief, live_criteria))
    problems.extend(_docker_dev_read_refusals(brief, dev_read_prefix))
    if pr == "-":
        problems.extend(_frozen_repo_refusals(repo, brief, frozen_repos or {}))
    if base_file is not None and repo:
        problems.extend(
            _src_frozen_refusals(ticket, repo, brief, frozen_repos or {}, base_file)
        )
    if pr == "-" and open_changes is not None and repo:
        named = set(_NAMES_CHANGE.findall(_unfenced(brief)))
        problems.extend(
            f"the pr cell is - but {ticket} has the open change {ref} of {repo} by the operator account, and the brief "
            f"names none of continues-pr=, supersedes-pr= or cites-pr= for it, so a lane would build a branch the "
            f"duplicate guard then refuses; fix: put {ref} in the pr cell and add continues-pr={ref}"
            for ref in open_changes(ticket, repo)
            if ref not in named
        )
    return tuple(problems)


#: The sentence the block of a code line's commit checks opens with; a brief that carries it takes no second block.
REPO_CHECKS_SENTENCE = "these checks refuse at commit, read them before writing"
#: ``(repo, base)`` to the text of that base branch's ``.pre-commit-config.yaml``, or None when it cannot be read.
ConfigReader = Callable[[str, str], str | None]
#: ``name#123`` in a config comment, spaced so the launch text never reads it as a pull request the line cites.
_COMMENT_REF = re.compile(r"(?<=[\w.-])#(?=\d)")


def base_file_reader(clone_root: Path, timeout_seconds: int) -> BaseFileReader:
    """Read one file of a repository at ``origin/<base>`` of its canonical clone, never its working tree."""

    def read(repo: str, base: str, path: str) -> str | None:
        clone = clone_root / repo.split("/")[-1]
        try:
            shown = subprocess.run(
                ["git", "-C", str(clone), "show", f"origin/{base}:{path}"],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            return None
        return shown.stdout if shown.returncode == 0 else None

    return read


def base_config_reader(clone_root: Path, timeout_seconds: int) -> ConfigReader:
    """Read a repository's pre-commit config at ``origin/<base>`` of its canonical clone."""
    read = base_file_reader(clone_root, timeout_seconds)
    return lambda repo, base: read(repo, base, ".pre-commit-config.yaml")


def repo_checks_block(brief: str, read_config: ConfigReader, ticket: str) -> str:
    """The block a code line's stored brief gains: each commit-stage ratchet covering a declared site, or why unread.

    The line's ticket contract counts as a declared path beside each site: a code lane writes it, so the hooks that
    judge it are told before the first commit although no ``fix-site`` or ``creates`` line names it.

    Empty for a read-only line, a line that declares no site, a brief that already carries the block and a config with
    no covering ratchet. It refuses nothing. The comments are fenced, so no intake rule reads them as the line's words,
    and each is a quoted line, so a premise check that skips quotes but not fences reads no ticket id in them.
    """
    if is_read_only(brief) or REPO_CHECKS_SENTENCE in brief:
        return ""
    declared: dict[tuple[str, str], list[str]] = {}
    for found in _SITE_LINE.finditer(_own_lines(brief)):
        declared.setdefault((found["repo"], found["base"]), []).append(found["path"])
    for paths in declared.values():
        paths.append(f"contracts/{ticket}.yaml")
    handler = create_handler_repo_commit_checks()
    said: list[str] = []
    for (repo, base), paths in declared.items():
        text = read_config(repo, base)
        result = (
            None
            if text is None
            else handler.handle(
                ModelRepoCommitChecksRequest(
                    config_text=text,
                    paths=tuple(dict.fromkeys(paths)),
                    contract_path=f"contracts/{ticket}.yaml",
                )
            )
        )
        if result is None or result.unreadable:
            why = result.unreadable if result else "no clone or no such file"
            said.append(
                f"The commit checks could not be read from {repo}@{base} .pre-commit-config.yaml: {why}."
            )
            continue
        for check in result.checks:
            said.append(
                f"- {check.hook_id} ({', '.join(f'{repo}@{base}:{p}' for p in check.paths)})"
            )
            said.extend(f"  > {_COMMENT_REF.sub(' #', line)}" for line in check.comment)
    if not said:
        return ""
    return "\n".join([f"{REPO_CHECKS_SENTENCE}:", "```text", *said, "```"])


#: The line a brief carries so the lane knows when the state it claims was measured.
READ_AT_RE = re.compile(
    r"^Read at:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ)\s*$", re.MULTILINE
)
READ_AT_FIX = (
    "carry a `Read at: <ISO UTC>` line (for example `Read at: 2026-12-16T03:00:00Z`) stating when the state the brief "
    "claims was read"
)


def read_at(brief: str) -> str | None:
    """The brief's ``Read at:`` time, or None."""
    found = READ_AT_RE.search(_unfenced(brief))
    return found.group(1) if found else None


PARK_WINDOW = timedelta(hours=24)
_SITE_LINE = re.compile(
    r"^[ \t]*(?P<kind>fix-site|creates):[ \t]*`?(?P<repo>[^@\s`]+)@(?P<base>[^:\s`]+):(?P<path>[^\s`]+)`?[ \t]*$",
    re.MULTILINE,
)
#: The one read-only rule: ``kind: analysis`` (or ``lane kind:``) after optional bullets, case ignored.
_KIND_ANALYSIS = re.compile(
    r"^[ \t]*(?:[-*][ \t]*)*(?:lane[ \t]+)?kind:[ \t]+analysis\b",
    re.MULTILINE | re.IGNORECASE,
)
#: A lab host token (host id, private address, ``.2nn`` suffix) or a lab node package name.
_LAB_NAME = re.compile(
    r"\bh\d{3}\b|\bnode_lab_\w+|(?<![\w.])(?:10|192\.168)\.\d{1,3}\.\d{1,3}(?:\.\d{1,3})?\b|(?<!\d)\.20\d\b"
)
#: A path under a user home or scratch tree: a file on the machine that built the line.
_MAC_PATH = re.compile(
    r"/(?:Users|home)/[^\s/]+/|(?<![\w.])~/|\$HOME\b|/(?:[\w.-]+/)*[\w.-]*scratch[\w.-]*/|/var/folders/"
)
#: Host cells that name the launching machine itself: a path it holds is readable there, so no MAC-BOUND refusal.
LAUNCHING_HOSTS = frozenset({"mac", "launching"})
#: The fit lines of the placement door: a quoted label (``AC1:`` after an optional checkbox), ``proves:``, ``appends-criterion:``.
_QUOTE_LABEL = re.compile(r"(?:[-*][ \t]*(?:\[.\][ \t]*)?)?(AC\d+)[ \t]*:")
_PROVES_LINE = re.compile(
    r"^[ \t]*[-*]?[ \t]*proves:[ \t]*(AC\d+(?:[ \t,]+AC\d+)*)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_APPENDS = re.compile(r"^[ \t]*appends-criterion:[ \t]*(AC\d+)\b", re.MULTILINE)
#: Every label an ``appends-criterion:`` line names; prose after the list is not read.
_APPENDED_LIST = re.compile(
    r"^[ \t]*appends-criterion:[ \t]*(AC\d+(?:[ \t]*,[ \t]*AC\d+)*)\b", re.MULTILINE
)
#: A saved patch file a brief cites (absolute, under ``$OMNI_HOME`` or relative to it), and the words that restore one.
_PATCH_FILE = re.compile(
    r"(?<![\w./$-])((?:\$\{?OMNI_HOME\}?/|/|\.?[\w.-]+/)[\w./-]*\.patch)(?![\w-])"
)
_RESTORES = re.compile(r"\b(?:restor|resum|appl)\w*", re.IGNORECASE)
_LABEL = re.compile(r"\bAC\d+\b")
#: The label a criterion's text opens with, and its separator: what the repair line writes again in one form.
_LABEL_PREFIX = re.compile(
    r"^[\s*_]*AC[-_ .]?\d+[a-zA-Z]?\b[*_]*\s*(?:(?::|\.|\)|\]|--|-|\u2014|\u2013)[*_]*\s*)?",
    re.IGNORECASE,
)
#: The ``proves:`` line as the remote-lane runner reads it for the CLAIM's ``delivers=`` cell: commas only.
_RUNNER_PROVES = re.compile(
    r"^[ \t]*[-*]?[ \t]*proves:[ \t]*(AC\d+(?:[ \t]*,[ \t]*AC\d+)*)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)
_KIND_CODE = re.compile(
    r"^[ \t]*(?:[-*][ \t]*)*(?:lane[ \t]+)?kind:[ \t]+code\b",
    re.MULTILINE | re.IGNORECASE,
)
_OWN_PR_NEW = re.compile(r"^[ \t]*own-pr=new[ \t]*$", re.MULTILINE)
#: A five whys report is cited by its file name; the words alone, or a ``-plan.md`` file, cite none.
_FIVE_WHYS_REPORT = re.compile(
    r"(?:five[-_]?whys|fivewhys)[\w./*-]*(?<!-plan)\.md\b", re.IGNORECASE
)
APPEND_VERB = "onex ticket append-criteria"
#: A pytest command as a falsifier writes it, up to the prose that follows it.
_PYTEST_COMMAND = re.compile(r"\bpytest\b([^,;`]*)")
_K_FILTER = re.compile(r"(?:^|\s)-k(?=[\s=\w'\"])")
_TESTS_ROOTS = frozenset({"tests", "tests/", "./tests", "./tests/"})
_NARROWER_PATH = re.compile(r"^(?:\./)?tests/.|\.py\b|::")
#: The first words of a falsifier a lane can run in its checkout; any other first word is prose or a live read.
_CHECKOUT_COMMANDS = frozenset(
    {
        "actionlint",
        "bash",
        "cd",
        "env",
        "git",
        "grep",
        "mypy",
        "npm",
        "npx",
        "pre-commit",
        "pytest",
        "python",
        "python3",
        "rg",
        "ruff",
        "sh",
        "shellcheck",
        "test",
        "uv",
    }
)
_ENV_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
_ROW_CELLS = ("lane", "ticket", "repo", "host", "pr", "brief", "model")
_PUBLIC_EXEMPT = ("fix-site:", "creates:", "Evidence", ">")


def park_key(ticket: str, pr: str, brief: str) -> str:
    """The park key: a sha1 of ticket, pull request and brief, never the line name."""
    return hashlib.sha1("\0".join((ticket, pr, brief)).encode()).hexdigest()


def is_read_only(brief: str) -> bool:
    """Whether the brief declares a read-only lane."""
    return _KIND_ANALYSIS.search(brief) is not None


def _norm(text: str) -> str:
    return " ".join(text.split())


def _in_tree(tree: Collection[str], path: str, *, parent_only: bool) -> bool:
    if not parent_only:
        return path in tree
    parent = path.rpartition("/")[0]
    return not parent or any(item.startswith(parent + "/") for item in tree)


def _site_refusals(
    brief: str, base_tree: Callable[[str, str], Collection[str]]
) -> list[str]:
    if is_read_only(brief):
        return []
    sites = list(_SITE_LINE.finditer(brief))
    for found in sites:
        tree = base_tree(found["repo"], found["base"])
        if _in_tree(tree, found["path"], parent_only=found["kind"] == "creates"):
            return []
    named = ", ".join(f"{m['repo']}@{m['base']}:{m['path']}" for m in sites)
    return [
        "SITE-UNDECLARED: "
        + (
            f"no declared site exists at its base ({named})"
            if sites
            else "the brief declares no site"
        )
        + "; fix: carry a `fix-site: <repo>@<base>:<path>` or `creates: <repo>@<base>:<path>` line naming a file "
        "that exists at the base, or `kind: analysis` for a read-only lane"
    ]


def _frozen_repo_refusals(
    repo: str, brief: str, frozen_repos: Mapping[str, ModelFrozenRepo]
) -> list[str]:
    """REPO-FROZEN for a code line whose repository takes no new work, unless every site it declares there stays there."""
    if is_read_only(brief):
        return []
    own = _own_lines(brief)
    destination = frozen_destination(
        _PATCH_ONLY.sub("", own),
        repo,
        {k: v.destination for k, v in frozen_repos.items()},
    )
    patch = _PATCH_ONLY.search(own)
    if destination is None or (patch and _TICKET.fullmatch(patch[1].rstrip(".,;"))):
        return []
    short = repo.split("/")[-1]
    sites = [m["path"] for m in _SITE_LINE.finditer(own) if m["repo"] == short]
    stays = frozen_repos[short].stays
    if sites and all(
        any(fnmatchcase(site, p + "*" if p.endswith("/") else p) for p in stays)
        for site in sites
    ):
        return []
    return [
        f"REPO-FROZEN: {short} takes no new work and {', '.join(sites) or 'the line'} is not on its list of what stays "
        f"there; fix: build it at {destination} and name that repository and site, or, for a live fault in code that has "
        "not moved yet, carry `patch-only=OMN-<n>` naming the ticket that moves it and make the file no larger"
    ]


def _src_frozen_refusals(
    ticket: str,
    repo: str,
    brief: str,
    frozen_repos: Mapping[str, ModelFrozenRepo],
    base_file: BaseFileReader,
) -> list[str]:
    """SRC-FROZEN-TEST for a test file a quoted falsifier names that a src-frozen repository lacks at its base.

    A file that exists at the base is an edit and passes. A repository whose declaration cannot be read refuses nothing.
    """
    if is_read_only(brief):
        return []
    named = dict.fromkeys(
        path
        for criterion in _quoted(ticket, brief)
        for path in _TEST_FILE.findall(criterion.partition("falsifier:")[2])
    )
    if not named:
        return []
    short = repo.split("/")[-1]
    base = next(
        (
            m["base"]
            for m in _SITE_LINE.finditer(_own_lines(brief))
            if m["repo"] == short
        ),
        "HEAD",
    )
    declared = base_file(short, base, SRC_FREEZE_DECLARATION)
    if declared is None:
        return []
    new = [path for path in named if base_file(short, base, path) is None]
    if not new:
        return []
    destinations = yaml.safe_load(declared)
    fallback = destinations["unlisted"]["destination"]
    out: list[str] = []
    for path in new:
        covering = [
            (len(prefix), item["destination"])
            for item in destinations["items"]
            for prefix in item["prefixes"]
            if path.startswith(prefix)
        ]
        destination = (
            frozen_repos[short].destination
            if short in frozen_repos
            else max(covering)[1]
            if covering
            else fallback
        )
        out.append(
            f"SRC-FROZEN-TEST: a falsifier names {path}, which {short} lacks at origin/{base}, and src-freeze refuses "
            f"a new code file there; fix: build it at {destination} and name that repository and its test file, or "
            "change the criterion to a test file that exists at the base"
        )
    return out


def _quoted(ticket: str, brief: str) -> list[str]:
    lines = [line.strip() for line in brief.splitlines()]
    if (head := f"ticket-criteria: {ticket}") not in lines:
        return []
    block = takewhile(lambda line: line.startswith(">"), lines[lines.index(head) + 1 :])
    return [_norm(line[1:]) for line in block]


def _criteria_refusals(
    ticket: str, brief: str, live_criteria: Collection[str]
) -> list[str]:
    if is_read_only(brief):
        return []
    if not live_criteria:
        return [
            f"NEEDS-CRITERIA: the live criteria of {ticket} were not supplied; fix: read the ticket before building the row"
        ]
    live = {_norm(item) for item in live_criteria}
    quoted = _quoted(ticket, brief)
    if not quoted or any(item not in live for item in quoted):
        return [
            f"CRITERIA-UNQUOTED: the brief carries no `ticket-criteria: {ticket}` block whose `>` lines each equal a "
            "live criterion; fix: copy the criteria from the live ticket"
        ]
    return []


def _repair(ticket: str, label: str, description: str) -> str:
    """The command that leaves ``label`` one text, or that the ticket is edited by hand.

    ``replace-criterion`` changes a checkbox line only, so a command is offered when replacing one such line with the
    later text of the body leaves one text."""
    said = [
        (line, text)
        for line in description.splitlines()
        if (text := item_text(line)) and canonical_ac_label(text) == label
    ]
    if said:
        newer = _LABEL_PREFIX.sub("", " ".join(said[-1][1].split()), count=1)
        replacement = f"- [ ] {label}: {newer}"
        for old, _text in said[:-1]:
            repaired = description.replace(old, replacement)
            if CRITERION_LINE_RE.match(old) and label not in doubled_labels(repaired):
                return (
                    f"fix: onex ticket replace-criterion {ticket} --line-file <old> "
                    f"--replacement-line-file <new>, with these two lines as <old> and <new>:\n{old}\n{replacement}"
                )
    return f"fix: edit {ticket} by hand so that one line carries {label}"


def doubled_label_refusals(ticket: str, brief: str, description: str) -> list[str]:
    """One refusal for each label the job proves that has two texts on its ticket; none for a read-only brief."""
    if is_read_only(brief):
        return []
    doubled = doubled_labels(description)
    return [
        f"DOUBLED-LABEL {ticket} {label}: two texts; {_repair(ticket, label, description)}"
        for label in delivers_of(brief)
        if label in doubled
    ]


def _own_lines(brief: str) -> str:
    """The line's own words: no fenced example and no quoted ticket text."""
    return "\n".join(
        line
        for line in _unfenced(brief).splitlines()
        if not line.lstrip().startswith(">")
    )


def _proved(brief: str) -> list[str]:
    """The labels the ``proves:`` lines name, in order, repeats kept."""
    return [
        label.upper()
        for found in _PROVES_LINE.finditer(brief)
        for label in _LABEL.findall(found[1])
    ]


def delivers_of(brief: str) -> tuple[str, ...]:
    """The job's delivers list: the labels its ``proves:`` lines name, in order, once each."""
    return tuple(dict.fromkeys(_proved(brief)))


def delivers_line(brief: str) -> str:
    """The ``proves:`` line the launch text adds so the runner's CLAIM carries the whole list; empty when it already will."""
    read = [
        label.upper()
        for found in _RUNNER_PROVES.finditer(brief)
        for label in _LABEL.findall(found[1].upper())
    ]
    wanted = delivers_of(brief)
    if tuple(dict.fromkeys(read)) == wanted:
        return ""
    return f"proves: {', '.join(wanted)}"


#: The exempt part of a continued line's list, the head's labels that stayed on it or ``none``, written by the two doors
#: and by nothing else: it keeps them out of the one-lane refusal when the plan step parses the line again (OMN-26961).
_HEAD_DELIVERS_LINE = re.compile(r"(?m)^head-delivers:[ \t]*(.*)$")
#: Any line a submitted brief writes under a key the doors write; each is dropped, so a line cannot exempt itself.
_HEAD_DELIVERS_WRITTEN = re.compile(
    r"(?m)^[ \t]*(?:head-delivers|delivers-corrected|scope-unresolved):.*(?:\n|$)"
)
#: The load's own line about a list it corrected, and each label that line says the ticket no longer holds open.
_CORRECTED_LINE = re.compile(r"(?m)^delivers-corrected:[ \t]*(.*)$")
_GONE_LABEL = re.compile(r"(AC\d+) is (?:not a criterion of|closed on) the ticket")
#: The two ways a brief says its pr cell is not continued.
_NOT_CONTINUED = re.compile(r"(?:cites|supersedes)-pr=([\w.-]+#\d+)")


class HeadDelivers(NamedTuple):
    """The ``delivers`` list of the contract a pull request's head changes, or why it was not read."""

    labels: tuple[str, ...]
    unread: str = ""


#: ``(repo#n, ticket)`` to the head's delivers list.
HeadDeliversReader = Callable[[str, str], HeadDelivers]


def head_delivers_reader(
    environ: Mapping[str, str],
    clone_root: Path,
    timeout_seconds: int,
    watcher_state: str,
) -> HeadDeliversReader:
    """Read ``delivers`` of ``contracts/<ticket>.yaml`` from the local clone at the PR watcher's head sha.

    ``watcher_state`` is the contract's state file under the registry root, read when the variable names none.
    """
    path = environ.get(WATCHER_STATE_ENV, "").strip() or watcher_state
    try:
        state = json.loads(Path(path).read_text())
        prs = dict(state.get("prs") or {})
    except (OSError, ValueError, AttributeError, TypeError):
        prs = {}

    def git(clone: Path, *args: str) -> str | None:
        try:
            done = subprocess.run(
                ["git", "-C", str(clone), *args],
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            return None
        return done.stdout.strip() if done.returncode == 0 else None

    def read(pr: str, ticket: str) -> HeadDelivers:
        facts = (prs.get(pr) or {}).get("facts") or {}
        head, base = str(facts.get("head_sha") or ""), str(facts.get("base") or "")
        if not head or not base:
            return HeadDelivers((), f"the PR watcher snapshot holds no head of {pr}")
        clone = clone_root / pr.partition("#")[0]
        contract = f"contracts/{ticket}.yaml"
        fork = git(clone, "merge-base", f"origin/{base}", head)
        changed = (
            None
            if fork is None
            else git(clone, "diff", "--name-only", fork, head, "--", contract)
        )
        if changed is None:
            return HeadDelivers(
                (), f"head {head} of {pr} cannot be read in the local clone"
            )
        if not changed:
            return HeadDelivers((), f"head {head} of {pr} changes no {contract}")
        shown = git(clone, "show", f"{head}:{contract}")
        try:
            data = None if shown is None else yaml.safe_load(shown)
        except yaml.YAMLError:
            data = None
        named = contract_delivers(data) if isinstance(data, Mapping) else ()
        labels = tuple(dict.fromkeys(label.upper() for label in named))
        if not labels or not all(_LABEL.fullmatch(label) for label in labels):
            return HeadDelivers(
                (), f"{contract} at head {head} of {pr} has no delivers list to read"
            )
        return HeadDelivers(labels)

    return read


def continues_change(pr: str, brief: str) -> bool:
    """Whether the launch text continues the pr cell: it names one the brief neither cites nor supersedes."""
    if not _PR_CELL.fullmatch(pr):
        return False
    own = _unfenced(brief)
    return pr in _CONTINUES.findall(own) or pr not in _NOT_CONTINUED.findall(own)


def head_delivers_of(brief: str) -> tuple[str, ...]:
    """The labels the load recorded from the pull request's head; empty when it read none."""
    return tuple(
        label
        for found in _HEAD_DELIVERS_LINE.finditer(brief)
        for label in _LABEL.findall(found[1])
    )


def without_head_delivers(brief: str) -> str:
    return _HEAD_DELIVERS_WRITTEN.sub("", brief)


def appended_labels(brief: str) -> tuple[str, ...]:
    """The labels the brief's own ``appends-criterion:`` lines name: criteria the job writes and then delivers."""
    return tuple(
        dict.fromkeys(
            label
            for found in _APPENDED_LIST.finditer(_own_lines(brief))
            for label in _LABEL.findall(found[1])
        )
    )


class ClaimedScope(NamedTuple):
    """What a claimed job holds: its list and the exempt part of it, as stored."""

    labels: tuple[str, ...]
    exempt: tuple[str, ...]


class CorrectedScope(NamedTuple):
    """The brief a door stores for a continued line, or why the job is refused."""

    brief: str
    notes: tuple[str, ...] = ()
    unresolved: str = ""
    refusals: tuple[str, ...] = ()


def _with_scope(
    brief: str,
    labels: Sequence[str],
    exempt: Sequence[str],
    notes: Sequence[str] = (),
    unresolved: str = "",
) -> str:
    """The brief with ``labels`` as its one ``proves:`` line and ``exempt`` stored as its own value."""
    out = [_PROVES_LINE.sub("", brief).rstrip("\n")]
    if labels:
        out.append(f"proves: {', '.join(labels)}")
    out.append(f"head-delivers: {', '.join(exempt) or 'none'}")
    if notes:
        out.append(f"delivers-corrected: {'; '.join(notes)}")
    if unresolved:
        out.append(f"scope-unresolved: {unresolved}")
    return "\n".join(out)


def _ticket_lines(description: str) -> dict[str, list[str]]:
    """Each label's lines on the ticket: its checkbox lines, or with none of those every line that carries it."""
    boxed: dict[str, list[str]] = {}
    bare: dict[str, list[str]] = {}
    for raw in description.splitlines():
        line = raw.strip()
        if label := canonical_ac_label(item_text(line)):
            (boxed if _BOXED.match(line) else bare).setdefault(label, []).append(line)
    return {**bare, **boxed}


def correct_delivers(
    ticket: str,
    brief: str,
    found: HeadDelivers,
    read_criteria: Callable[[], Collection[str] | None],
    claimed: ClaimedScope | None = None,
) -> CorrectedScope:
    """The one rule of both doors for the list of a continued line (OMN-28196 AC4).

    A claimed job gets back what it claimed. Otherwise the list is the head's open labels, the author's open labels and
    every appended label that is not closed; only head labels on it are exempt from the one-lane refusal. A label with
    two lines on the ticket refuses the job, and a difference between the lists never does.
    """
    brief = without_head_delivers(brief)
    if claimed is not None:
        return CorrectedScope(_with_scope(brief, claimed.labels, claimed.exempt))
    typed, appended, head = delivers_of(brief), appended_labels(brief), found.labels
    candidates = tuple(dict.fromkeys((*typed, *appended, *head)))
    criteria = read_criteria()
    description = "\n".join(criteria or ())
    lines = _ticket_lines(description)
    judged = not is_read_only(brief)
    if judged and (twice := [c for c in candidates if len(lines.get(c, ())) > 1]):
        doubled = doubled_labels(description)
        return CorrectedScope(
            brief,
            refusals=tuple(
                f"DOUBLED-LABEL {ticket} {label}: two lines; "
                + (
                    _repair(ticket, label, description)
                    if label in doubled
                    else f"fix: edit {ticket} by hand so that one line carries {label}"
                )
                for label in twice
            ),
        )
    labels: list[str] = []
    notes: list[str] = []
    for label in candidates:
        line = lines.get(label, [""])[0]
        if _TICKED.match(line):
            notes.append(f"{label} is closed on the ticket")
        elif lines and not line and label not in appended:
            notes.append(f"{label} is not a criterion of the ticket")
        else:
            labels.append(label)
            if lines and not line:
                notes.append(f"{label} is pending: the ticket does not show it yet")
    if lines:
        # A quoted label that is no candidate is said too, so that no refusal offers it back.
        for label in (name for name, _ in _labelled(_quoted(ticket, brief))):
            line = lines.get(label, [""])[0]
            if label in candidates:
                continue
            if _TICKED.match(line):
                notes.append(f"{label} is closed on the ticket")
            elif not line:
                notes.append(f"{label} is not a criterion of the ticket")
    ordered = (
        typed
        if set(labels) == set(typed)
        else tuple(sorted(labels, key=lambda label: int(label[2:])))
    )
    exempt = tuple(c for c in ordered if c in head and (not lines or c in lines))
    unread = [found.unread] if found.unread else []
    if not lines:
        unread.append(
            f"the ticket {ticket} cannot be read"
            if criteria is None
            else f"the ticket {ticket} shows no labelled criteria"
        )
    unresolved = "; ".join(unread)
    stored = _with_scope(brief, ordered, exempt, notes, unresolved)
    written = {
        label: f"{label}: {_LABEL_PREFIX.sub('', item_text(said[0]), count=1)}"
        for label, said in lines.items()
    }
    refusals = _unprovable_refusals(ticket, stored, written) if judged else []
    return CorrectedScope(stored, tuple(notes), unresolved, tuple(refusals))


def _patch_delivers(patch: str, contract: str) -> tuple[str, ...]:
    """The ``delivers`` list of ``contract`` as the patch leaves it; empty when no hunk of the patch shows it."""
    named: tuple[str, ...] = ()
    for section in re.split(r"(?m)^diff --git ", patch)[1:]:
        header, _, body = section.partition("\n")
        if not header.endswith(f" b/{contract}"):
            continue
        # The new side of each hunk; an unindented marker ends a list that a hunk cuts off.
        after = "\n".join(
            "#" if line.startswith("@@") else line[1:]
            for line in body.splitlines()
            if line.startswith(("@@", " ", "+")) and not line.startswith("+++ ")
        )
        found = re.search(r"(?m)^delivers:.*(?:\n(?:[ \t-].*)?)*", after)
        if found is None:
            continue
        try:
            data = yaml.safe_load(found[0])
        except yaml.YAMLError:
            continue
        if isinstance(data, Mapping):
            named = tuple(label.upper() for label in contract_delivers(data))
    return named if all(_LABEL.fullmatch(label) for label in named) else ()


def saved_patch_refusals(ticket: str, brief: str, registry_root: Path) -> list[str]:
    """A line restoring a saved patch whose ticket contract delivers other labels than its ``proves:`` line.

    A patch this host cannot read, or one that shows no ``delivers`` list, refuses nothing.
    """
    own = _own_lines(brief)
    if is_read_only(brief) or not _RESTORES.search(own):
        return []
    wanted = delivers_of(brief)
    refusals: list[str] = []
    for cited in dict.fromkeys(_PATCH_FILE.findall(own)):
        relative = re.sub(r"^\$\{?OMNI_HOME\}?/", "", cited)
        try:
            text = (registry_root / relative).read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            continue
        held = _patch_delivers(text, f"contracts/{ticket}.yaml")
        if held and set(held) != set(wanted):
            refusals.append(
                f"PATCH-DELIVERS {ticket} saved patch {cited} delivers {', '.join(held)} in "
                f"contracts/{ticket}.yaml, and the line's `proves:` names {', '.join(wanted) or 'none'}; "
                f"fix: put `proves: {', '.join(held)}` in the brief, or cite the patch that delivers its labels"
            )
    return refusals


def open_labels(ticket: str, brief: str) -> tuple[str, ...]:
    """The unticked labels of the ticket's criteria as the brief quotes them."""
    return tuple(label for label, _ in _labelled(_quoted(ticket, brief)))


def labels_one_lane_cannot_show(criteria: Mapping[str, str]) -> tuple[str, ...]:
    """The labels of ``criteria`` (label to the criterion as the ticket writes it) that CRITERIA-FIT refuses in a code
    line's ``proves:``."""
    out: list[str] = []
    for label, line in criteria.items():
        item = _norm(line).lstrip("> ")
        found = _QUOTE_LABEL.match(item)
        if _outruns_lane(item[found.end() :].strip() if found else item):
            out.append(label)
    return tuple(out)


def _outruns_lane(criterion: str) -> bool:
    """Whether one lane cannot show the criterion.

    It is ``integrated:``, its falsifier starts with no command a lane can run in its checkout, or it runs the whole
    tests tree behind only a ``-k`` filter. A criterion with no ``falsifier:`` is not judged by its first word.
    """
    if criterion.lower().startswith("integrated:"):
        return True
    _, marker, falsifier = criterion.rpartition("falsifier:")
    if marker:
        words = dropwhile(_ENV_ASSIGNMENT.match, falsifier.split())
        if next(words, "").strip("`'\",;") not in _CHECKOUT_COMMANDS:
            return True
    for command in _PYTEST_COMMAND.findall(criterion.partition("falsifier:")[2]):
        words = command.split()
        if (
            _K_FILTER.search(command)
            and any(word in _TESTS_ROOTS for word in words)
            and not any(_NARROWER_PATH.search(word) for word in words)
        ):
            return True
    return False


#: The same rule for the producers that derive lines, so they claim only what the door would accept.
outruns_lane = _outruns_lane


def _unprovable_refusals(
    ticket: str, brief: str, ticket_lines: Mapping[str, str] | None = None
) -> list[str]:
    """A code line may not claim to prove a criterion its one lane cannot show.

    A label is judged by the ticket's own line when the caller read it, else by the line the brief quotes.
    """
    if not _KIND_CODE.search(_own_lines(brief)):
        return []
    quoted = {
        found[1]: item
        for item in _quoted(ticket, brief)
        if (found := _QUOTE_LABEL.match(item))
    }
    written = {**quoted, **(ticket_lines or {})}
    named = delivers_of(brief)
    claimed = head_delivers_of(brief)
    stuck = list(
        labels_one_lane_cannot_show(
            {c: written.get(c, "") for c in named if c not in claimed}
        )
    )
    if not stuck:
        return []
    fix = (
        f"prove a lane-provable criterion or append one with `{APPEND_VERB} {ticket} --label ACn --line-file <f>` "
        "and declare `appends-criterion: ACn`"
    )
    if provable := [label for label in named if label not in stuck]:
        fix = (
            f"split it in two: one code line with `proves: {', '.join(provable)}`, and one proving line with "
            f"`proves: {', '.join(stuck)}` that waits for the merge"
        )
    return [
        f"CRITERIA-FIT {ticket} `proves:` names {', '.join(stuck)}, which one lane cannot show: an `integrated:` "
        "criterion, a falsifier that starts with no command a lane can run in its checkout, or one running pytest "
        f"over the whole tests tree behind only a -k filter; fix: {fix}"
    ]


def _is_five_whys_repair(brief: str) -> bool:
    """A code line on a new pull request whose own words cite a five whys report."""
    own = _own_lines(brief)
    return bool(
        _KIND_CODE.search(own)
        and _OWN_PR_NEW.search(own)
        and _FIVE_WHYS_REPORT.search(own)
    )


def _five_whys_refusals(ticket: str, brief: str) -> list[str]:
    """A five whys repair on a new pull request appends the criterion it proves; ``proves:`` alone is refused."""
    if not _is_five_whys_repair(brief) or _APPENDS.search(_own_lines(brief)):
        return []
    return [
        f"CRITERIA-FIT {ticket} takes a repair from a five whys report on a new pull request, and the line carries "
        f"no `appends-criterion:` line: a `proves:` line alone can name a criterion the repair does not prove; "
        f"fix: order the first step `{APPEND_VERB} {ticket} --label ACn --line-file <f>` for the criterion this "
        "change proves and declare `appends-criterion: ACn`"
    ]


def _lines_to_put(ticket: str, brief: str, live_criteria: Collection[str]) -> str:
    """The exact lines that answer a CRITERIA-FIT refusal; empty when no criterion label of the ticket is known.

    The appended label is above every label of the live criteria and the quote. ``proves:`` names the quoted, unticked
    labels one lane can show, and is never offered to a five whys repair, which has to append.
    """
    quoted = _quoted(ticket, brief)
    known = [*live_criteria, *quoted]
    if not any(_QUOTE_LABEL.match(_norm(item)) for item in known):
        return ""
    label = _next_label(known)
    text = (
        f"; lines to put in the brief, replacing any `proves:` line: `appends-criterion: {label}` with the first "
        f"step `{APPEND_VERB} {ticket} --label {label} --line-file <f>`"
    )
    gone = {
        label
        for said in _CORRECTED_LINE.findall(brief)
        for label in _GONE_LABEL.findall(said)
    }
    provable = dict.fromkeys(
        name for name, showable in _labelled(quoted) if showable and name not in gone
    )
    if provable and not _is_five_whys_repair(brief):
        text += (
            f", or `proves: {', '.join(provable)}` cut to the labels this change proves"
        )
    return text


def _criteria_fit_refusals(
    ticket: str, brief: str, live_criteria: Collection[str]
) -> list[str]:
    """Each CRITERIA-FIT refusal, ending in the lines to put in the brief."""
    refusals = _fit_refusals(ticket, brief)
    if not refusals:
        return []
    lines = _lines_to_put(ticket, brief, live_criteria)
    return [refusal + lines for refusal in refusals]


def _fit_refusals(ticket: str, brief: str) -> list[str]:
    """The placement door's CRITERIA-FIT: a code line proves a label of its own quote or orders the step appending one."""
    if is_read_only(brief):
        return []
    if unprovable := _unprovable_refusals(ticket, brief):
        return unprovable
    if APPEND_VERB in brief and _APPENDS.search(brief):
        return []
    quote = [m[1] for q in _quoted(ticket, brief) if (m := _QUOTE_LABEL.match(q))]
    named = _proved(brief)
    # A line a door corrected carries its appended labels in ``proves:``; they are not in the quote yet.
    claimed = head_delivers_of(brief)
    corrected = _HEAD_DELIVERS_LINE.search(brief)
    known = {*quote, *claimed, *(appended_labels(brief) if corrected else ())}
    if not named and (said := _CORRECTED_LINE.search(brief)):
        why = f"no label is left for `proves:` after the ticket was read ({said[1]})"
    elif not named:
        why = "it carries no `proves:` line and no `appends-criterion:` line with the verb named"
    elif stray := [label for label in dict.fromkeys(named) if label not in known]:
        why = f"`proves:` names {', '.join(stray)}, not a label of the quote ({', '.join(quote) or 'none'})"
    else:
        return _five_whys_refusals(ticket, brief)
    return [
        f"CRITERIA-FIT {ticket} lists no criterion this change is shown to prove: {why}; fix: add `proves: AC<n>` "
        f"with a quoted label this change proves, or order the first step `{APPEND_VERB} {ticket} --label ACn "
        "--line-file <f>` for the criterion this change proves and declare `appends-criterion: ACn`, or choose a "
        "ticket that lists one"
    ]


def _whole_path(text: str, found: re.Match[str]) -> str:
    """The whitespace-delimited token that holds the match, so the refusal names the whole path."""
    start = text.rfind(" ", 0, found.start()) + 1
    end = text.find(" ", found.end())
    return text[start : end if end >= 0 else len(text)].strip("`'\"(),.")


def _text_refusals(
    brief: str, repo: str, public_repos: Collection[str], host: str = ""
) -> list[str]:
    on_launcher = host.strip().lower() in LAUNCHING_HOSTS
    out: list[str] = []
    for number, line in enumerate(brief.splitlines(), 1):
        text = line.strip()
        if text.startswith(">"):
            continue
        public = repo in public_repos and not text.startswith(_PUBLIC_EXEMPT)
        if public and (found := _LAB_NAME.search(text)):
            out.append(
                f"PUBLIC-LAB: line {number} names a lab host or node ({found.group(0)}) in a public repository; "
                "fix: say it in a fix-site, creates, Evidence or quote line, or leave it out"
            )
        if not on_launcher and (found := _MAC_PATH.search(text)):
            out.append(
                f"MAC-BOUND: line {number} names a path on the launching machine ({_whole_path(text, found)}); "
                "fix: inline the content into the brief"
            )
    return out


def public_lab_refusals(
    brief: str, repo: str, public_repos: Collection[str], base_file: BaseFileReader
) -> tuple[str, ...]:
    """What a public repository's line may not carry at queue-load (OMN-27340): a lab host name outside the exempt
    lines, or a lab node no public repository's base branch holds, anywhere but a quote line (a ``creates:`` line adds it)."""
    if repo not in public_repos:
        return ()

    def on_base(node: str) -> bool:
        return any(
            base_file(name, base, f"src/{name}/nodes/{node}/contract.yaml") is not None
            for name in public_repos
            for base in (SITE_BASE, "main")
        )

    out: list[str] = []
    for number, line in enumerate(brief.splitlines(), 1):
        text = line.strip()
        if text.startswith(">"):
            continue
        for name in dict.fromkeys(found[0] for found in _LAB_NAME.finditer(text)):
            if name.startswith("node_lab_"):
                if not on_base(name):
                    out.append(
                        f"PUBLIC-LAB: line {number} adds a lab node ({name}) to a public repository; "
                        "fix: put the node in a private repository or give it a name outside the lab pattern"
                    )
            elif not text.startswith(_PUBLIC_EXEMPT):
                out.append(
                    f"PUBLIC-LAB: line {number} names a lab host ({name}) in a public repository; "
                    "fix: write `a lab host`, or say it in an Evidence or quote line"
                )
    return tuple(out)


def _parked_within_window(parked: Mapping[str, str], key: str, now: str) -> bool:
    when = parked.get(key)
    if when is None:
        return False
    stamp = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(UTC)
    current = datetime.fromisoformat(now.replace("Z", "+00:00")).astimezone(UTC)
    return current - PARK_WINDOW <= stamp <= current


_READING_UNIT = re.compile(
    r"Integration reading unit|read one run line of the change", re.IGNORECASE
)
READING_REPEAT_FIX = (
    "fix: wait for the next dev image roll, or, when the receipt names the missing trigger, "
    "file that trigger as its own ticket"
)


def _utc(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(UTC)


def reading_repeat_refusals(
    ticket: str,
    brief: str,
    last_partial_at: PartialAt | None,
    latest_roll_at: RollAt | None,
) -> tuple[str, ...]:
    """READING-REPEAT for a read-only reading line whose ticket's newest reading ended partial after the latest roll.

    A reader that is absent, raises, answers none or answers an unparseable time refuses nothing.
    """
    if (
        last_partial_at is None
        or latest_roll_at is None
        or not is_read_only(brief)
        or not _READING_UNIT.search(_unfenced(brief))
    ):
        return ()
    try:
        partial = last_partial_at(ticket)
        roll = latest_roll_at()
        if not partial or not roll or _utc(partial) <= _utc(roll):
            return ()
    except (OSError, ValueError):
        return ()
    return (
        f"READING-REPEAT {ticket} ended a reading partial at {partial}, after the latest dev image roll at {roll}; "
        f"a repeat reads the same image; {READING_REPEAT_FIX}",
    )


#: The words of a line that reads whether a change or criterion is running.
_RUNNING_READ = re.compile(r"\bseen running\b|\bchange where it runs\b", re.IGNORECASE)
_WHETHER_LABEL_RUNNING = re.compile(
    r"\bwhether (?:AC\d+|the criterion) is running\b", re.IGNORECASE
)
_TRIGGER_LINE = re.compile(
    r"^[ \t]*(?:[-*][ \t]*)?trigger:[ \t]*(?:command|event|schedule)[ \t]+(\S.*?)[ \t]*$",
    re.MULTILINE | re.IGNORECASE,
)


def reading_trigger_refusals(ticket: str, brief: str) -> tuple[str, ...]:
    """READING-NO-TRIGGER for a read-only line that reads whether a criterion is running and names nothing that runs it.

    The line's own words are read, never a fenced example or quoted ticket text. A line reads a criterion when its
    ``proves:`` names a label, or it asks whether that criterion is running.
    """
    if not is_read_only(brief):
        return ()
    own = "\n".join(
        line
        for line in _unfenced(brief).splitlines()
        if not line.lstrip().startswith(">")
    )
    if not (
        _WHETHER_LABEL_RUNNING.search(own)
        or (_PROVES_LINE.search(own) and _RUNNING_READ.search(own))
    ) or any(
        found[1].lower() not in _PLACEHOLDERS for found in _TRIGGER_LINE.finditer(own)
    ):
        return ()
    return (
        f"READING-NO-TRIGGER {ticket} reads whether a criterion is running and names nothing that makes the path "
        "run; fix: name the command, event or schedule that makes it run with a "
        "`trigger: command|event|schedule <name>` line",
    )


def row_verdict(
    ticket: str,
    repo: str,
    pr: str,
    brief: str,
    *,
    live_criteria: Collection[str],
    base_tree: Callable[[str, str], Collection[str]],
    public_repos: Collection[str],
    parked: Mapping[str, str],
    now: str,
    kept_out: KeptOut | None = None,
    open_changes: OpenChanges | None = None,
    environ: Mapping[str, str] | None = None,
    last_partial_at: PartialAt | None = None,
    latest_roll_at: RollAt | None = None,
    host: str = "",
) -> tuple[str, ...]:
    """Every refusal of one line, none when it may be sent; a row parked within 24 hours and still refused is one ``PARKED``."""
    refusals = [
        *intake_problems(
            ticket,
            pr,
            brief,
            kept_out=kept_out,
            environ=environ,
            repo=repo,
            open_changes=open_changes,
            live_criteria=live_criteria,
        ),
        *_site_refusals(brief, base_tree),
        *_criteria_refusals(ticket, brief, live_criteria),
        *_text_refusals(brief, repo, public_repos, host),
        *reading_repeat_refusals(ticket, brief, last_partial_at, latest_roll_at),
        *reading_trigger_refusals(ticket, brief),
    ]
    if refusals and _parked_within_window(parked, park_key(ticket, pr, brief), now):
        return (f"PARKED {'; '.join(refusals)}",)
    return tuple(refusals)


def batch_verdicts(
    rows: Sequence[Sequence[str]],
    *,
    live_criteria: Collection[str],
    base_tree: Callable[[str, str], Collection[str]],
    public_repos: Collection[str],
    parked: Mapping[str, str],
    now: str,
    kept_out: KeptOut | None = None,
    open_changes: OpenChanges | None = None,
    environ: Mapping[str, str] | None = None,
    last_partial_at: PartialAt | None = None,
    latest_roll_at: RollAt | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    """Exactly one ``(name, refusals)`` pair per input row, in order; a short row, blank name, comment or repeat is refused."""
    out: list[tuple[str, tuple[str, ...]]] = []
    seen: set[str] = set()
    for cells in rows:
        name = cells[0].strip() if cells else ""
        if name.startswith("#"):
            out.append((name, ("COMMENT-LINE a comment is not a queue line",)))
        elif len(cells) < len(_ROW_CELLS):
            out.append(
                (name, (f"SHORT-ROW {len(cells)} cells, not {len(_ROW_CELLS)}",))
            )
        elif not name:
            out.append((name, ("BLANK-NAME the line carries no name",)))
        elif name in seen:
            out.append((name, (f"DUPLICATE {name}",)))
        else:
            ticket, repo, host, pr = (c.strip() for c in cells[1:5])
            out.append(
                (
                    name,
                    row_verdict(
                        ticket,
                        repo,
                        pr,
                        cells[5].replace("\\n", "\n"),
                        live_criteria=live_criteria,
                        base_tree=base_tree,
                        public_repos=public_repos,
                        parked=parked,
                        now=now,
                        kept_out=kept_out,
                        open_changes=open_changes,
                        environ=environ,
                        last_partial_at=last_partial_at,
                        latest_roll_at=latest_roll_at,
                        host=host,
                    ),
                )
            )
        if name:
            seen.add(name)
    return out


PARK_REASON_NEEDS_SITE = "needs-site"
SITE_BASE = "dev"
#: A repository-relative file path a ticket's text names.
_NAMED_PATH = re.compile(r"(?<![\w./-])((?:[\w.-]+/)+[\w.-]+\.\w+)(?![\w/])")
_READ_ONLY_ASK = re.compile(
    r"read-only|\banalysis only\b|\bno code changes?\b", re.IGNORECASE
)

TreeFor = Callable[[str, str], Collection[str]]
PrFile = str | tuple[str, str]


class SiteDecision(NamedTuple):
    """How a producer declares a row's site: the line to write, or the park reason."""

    kind: str
    line: str
    reason: str


def load_baseline(text: str) -> frozenset[str]:
    """The paths of a baseline file (``#`` comments and blank lines dropped)."""
    return frozenset(
        item
        for raw in text.splitlines()
        if (item := raw.strip()) and not item.startswith("#")
    )


def _named_paths(text: str) -> list[str]:
    return list(dict.fromkeys(_NAMED_PATH.findall(text)))


def declare_row_site(
    ticket_title: str,
    ticket_text: str,
    pr_files: Sequence[PrFile] | None,
    repo: str,
    tree_for: TreeFor,
    *,
    baseline: Collection[str] = (),
    base: str = SITE_BASE,
) -> SiteDecision:
    """The site a producer declares: ``kind: analysis`` for a read-only ask, else the first usable path at the base; none parks."""
    text = f"{ticket_title}\n{ticket_text}"
    if _READ_ONLY_ASK.search(text):
        return SiteDecision("analysis", "kind: analysis", "")
    tree = tree_for(repo, base)
    named = [path for path in _named_paths(text) if path in tree]
    chosen = ""
    if pr_files is None:
        chosen = named[0] if named else ""
    else:
        pairs = [(item, "") if isinstance(item, str) else item for item in pr_files]
        changed = [
            path for path, status in pairs if status != "removed" and path in tree
        ]
        named_changed = [path for path in changed if path in named]
        usable = [path for path in changed if path not in baseline]
        pick = named_changed or usable
        chosen = pick[0] if pick else ""
    if not chosen:
        return SiteDecision("park", "", PARK_REASON_NEEDS_SITE)
    return SiteDecision("site", f"fix-site: {repo}@{base}:{chosen}", "")


def declare_or_park(
    ticket: str,
    pr: str,
    brief: str,
    decision: SiteDecision | ProvesDecision,
    *,
    parked: Mapping[str, str],
    now: str,
) -> tuple[str | None, str | None]:
    """``(line, park_key)``: the line for the brief, or None with the park key to record once; ``(None, None)`` if parked or refused."""
    if decision.kind == "refuse":
        return None, None
    if decision.kind != "park":
        return decision.line, None
    key = park_key(ticket, pr, brief)
    if _parked_within_window(parked, key, now):
        return None, None
    return None, key


PARK_REASON_TICKET_CLOSED = "ticket-closed"
PARK_REASON_NO_LABELLED_CRITERIA = "no-labelled-criteria"
PARK_REASON_DELIVERS_NONE = "contract-delivers-none"
SCOPE_UNDECLARED = "SCOPE-UNDECLARED"
_CLOSED_STATES = frozenset({"done", "duplicate"})
_TICKED = re.compile(r"^[-*][ \t]*\[[xX]\]")
_BOXED = re.compile(r"^[-*][ \t]*\[.\]")


class ProvesDecision(NamedTuple):
    """How a producer declares the criteria of a continuing-pull-request row: a ``proves:`` line, the park, or the refusal."""

    kind: str
    line: str
    reason: str
    proves: tuple[str, ...] = ()
    draft: str = ""


def _labelled(criteria: Collection[str]) -> list[tuple[str, bool]]:
    """``(label, showable)`` per labelled, unticked criterion, in order; showable by the door's own one-lane rule."""
    out: list[tuple[str, bool]] = []
    for raw in criteria:
        text = raw.strip()
        normed = _norm(text)
        match = _QUOTE_LABEL.match(normed)
        if match and not _TICKED.match(text):
            out.append((match[1], not _outruns_lane(normed[match.end() :].strip())))
    return out


def _next_label(criteria: Collection[str]) -> str:
    """The first ``AC<n>`` above every label the ticket already carries, ticked ones included."""
    used = [
        int(match[1][2:])
        for raw in criteria
        if (match := _QUOTE_LABEL.match(_norm(raw)))
    ]
    return f"AC{max(used, default=0) + 1}"


def _scope_refusal(
    pr: str, ticket: str, live: Sequence[str], live_criteria: Collection[str]
) -> str:
    """Why a row that declares no criterion is refused, with the exact cell to add."""
    if cell := ", ".join(dict.fromkeys(live)):
        fix = f"add the line `proves: {cell}`, cut to the labels this change proves"
    else:
        added = _next_label(live_criteria)
        fix = (
            f"run `{APPEND_VERB} {ticket} --label {added} --line-file <f>` for the criterion this change proves, "
            f"then add the line `proves: {added}`"
        )
    return (
        f"{SCOPE_UNDECLARED} {pr} on {ticket}: neither `delivers:` of contracts/{ticket}.yaml nor its title names an "
        f"open criterion one lane can show; fix: before the line is loaded, {fix}"
    )


def _park_draft(pr: str, ticket: str, reason: str, contract: Mapping[str, Any]) -> str:
    """The park row: the draft of the ticket a minter writes, from the contract's own title and requirements."""
    reqs = contract.get("requirements") or []
    statements = [
        str(r["statement"]).strip()
        for r in reqs
        if isinstance(r, Mapping) and r.get("statement")
    ]
    title = str(contract.get("title") or "").strip()
    parts = [f"park: {reason}", f"pr={pr}", f"ticket={ticket}"]
    if title:
        parts.append(f"title: {title}")
    parts.extend(f"requirement: {s}" for s in statements)
    return " | ".join(parts)


def declare_row_proves(
    pr: str,
    ticket: str,
    ticket_title: str,
    ticket_state: str,
    live_criteria: Collection[str],
    pr_title: str,
    contract: Mapping[str, Any] | None,
) -> ProvesDecision:
    """The criteria a continuing-pull-request row proves: its contract's delivered labels, else a label its title names.

    The scope is set here, before the CLAIM, because the pre-pull-request check refuses a lane that changes it. With
    neither, the row is refused with the ``proves:`` cell to add. A label one lane cannot show is never named, because
    the door refuses it on a code line.
    """
    del ticket_title
    data: Mapping[str, Any] = contract or {}
    labelled = _labelled(live_criteria)
    live = [label for label, showable in labelled if showable]
    delivers = data.get("delivers") if contract is not None else None
    reason = ""
    if ticket_state.strip().lower() in _CLOSED_STATES:
        reason = PARK_REASON_TICKET_CLOSED
    elif not labelled:
        reason = PARK_REASON_NO_LABELLED_CRITERIA
    elif isinstance(delivers, list) and not delivers:
        reason = PARK_REASON_DELIVERS_NONE
    if reason:
        return ProvesDecision(
            "park", "", reason, (), _park_draft(pr, ticket, reason, data)
        )
    delivered = [
        label for label in live if isinstance(delivers, list) and label in delivers
    ]
    named = [label for label in live if label in _LABEL.findall(pr_title)]
    chosen = list(dict.fromkeys(delivered or named))
    if chosen:
        return ProvesDecision(
            "proves", f"proves: {' '.join(chosen)}", "", tuple(chosen)
        )
    return ProvesDecision("refuse", "", _scope_refusal(pr, ticket, live, live_criteria))


ROW_WRITE = "write"
ROW_PARK = "park"
ROW_PARKED = "parked"
ROW_REFUSED = "refused"

#: The reason of a row whose ticket was not read: its criteria are unknown, which is not the same as none.
TICKET_UNREAD = "ticket-unread"


class ProducerRow(NamedTuple):
    """What a producer does with one row: write ``brief``, record a park once, skip a parked row, or drop a refused one."""

    status: str
    brief: str
    refusals: tuple[str, ...] = ()
    park_key: str | None = None
    reason: str = ""


def _quote_block(ticket: str, live_criteria: Collection[str]) -> str:
    return "\n".join(
        [f"ticket-criteria: {ticket}", *(f"> {_norm(c)}" for c in live_criteria)]
    )


def build_producer_row(
    ticket: str,
    repo: str,
    pr: str,
    body: str,
    *,
    ticket_title: str,
    ticket_text: str,
    ticket_state: str,
    live_criteria: Collection[str] | None,
    pr_files: Sequence[PrFile] | None,
    pr_title: str,
    contract: Mapping[str, Any] | None,
    tree_for: TreeFor,
    public_repos: Collection[str],
    parked: Mapping[str, str],
    now: str,
    baseline: Collection[str] = (),
    kept_out: KeptOut | None = None,
    open_changes: OpenChanges | None = None,
    environ: Mapping[str, str] | None = None,
    last_partial_at: PartialAt | None = None,
    latest_roll_at: RollAt | None = None,
    base: str = SITE_BASE,
    head_delivers: HeadDeliversReader | None = None,
) -> ProducerRow:
    """The one call a fill producer makes per row: declare the site, quote the live criteria, name what it proves, ask the door.

    ``live_criteria`` is None when the ticket was not read; a code row is then refused and never parked.
    A row whose site or criteria cannot be declared is parked once (``park``, then ``parked`` for 24 hours) and a row the
    door still refuses is ``refused`` with every reason; only ``write`` rows go to the queue.
    """
    site = declare_row_site(
        ticket_title,
        ticket_text,
        pr_files,
        repo,
        tree_for,
        baseline=baseline,
        base=base,
    )
    line, key = declare_or_park(ticket, pr, body, site, parked=parked, now=now)
    if line is None:
        status = ROW_PARK if key else ROW_PARKED
        return ProducerRow(status, "", (), key, site.reason)
    if live_criteria is None and site.kind != "analysis":
        why = (
            f"TICKET-UNREAD {pr} on {ticket}: the ticket was not read, so its criteria are unknown; "
            "no line is written or parked until it is read"
        )
        return ProducerRow(ROW_REFUSED, "", (why,), reason=TICKET_UNREAD)
    live_criteria = live_criteria or ()
    parts = [line]
    read_head, unnamed = None, ""
    if site.kind != "analysis":
        if head_delivers is not None and continues_change(pr, body):
            read_head = head_delivers
        proves = declare_row_proves(
            pr, ticket, ticket_title, ticket_state, live_criteria, pr_title, contract
        )
        if proves.kind == "refuse":
            # A continued row may still get its list from the head and its own lines.
            if read_head is None:
                return ProducerRow(ROW_REFUSED, "", (proves.reason,))
            unnamed = proves.reason
            parts.append(_quote_block(ticket, live_criteria))
        else:
            pline, pkey = declare_or_park(
                ticket, pr, body, proves, parked=parked, now=now
            )
            if pline is None:
                status = ROW_PARK if pkey else ROW_PARKED
                return ProducerRow(status, "", (), pkey, proves.reason)
            parts += [_quote_block(ticket, live_criteria), pline]
    brief = "\n".join([*parts, body])
    if read_head is not None:
        scope = correct_delivers(
            ticket, brief, read_head(pr, ticket), lambda: live_criteria
        )
        if scope.refusals:
            return ProducerRow(ROW_REFUSED, "", scope.refusals)
        if unnamed and not delivers_of(scope.brief):
            return ProducerRow(ROW_REFUSED, "", (unnamed,))
        brief = scope.brief
        for said in (*scope.notes, scope.unresolved):
            if said:
                sys.stderr.write(f"lane-queue DELIVERS {pr} on {ticket}: {said}\n")
    refusals = row_verdict(
        ticket,
        repo,
        pr,
        brief,
        live_criteria=live_criteria,
        base_tree=tree_for,
        public_repos=public_repos,
        parked=parked,
        now=now,
        kept_out=kept_out,
        open_changes=open_changes,
        environ=environ,
        last_partial_at=last_partial_at,
        latest_roll_at=latest_roll_at,
    )
    if refusals:
        return ProducerRow(ROW_REFUSED, "", refusals)
    return ProducerRow(ROW_WRITE, brief)


HOLD_REASON_DRAFT = "draft-held"
HOLD_REASON_UMBRELLA = "umbrella-title"
_TITLE_TICKET = re.compile(r"\bOMN-\d+\b")


class RowHold(NamedTuple):
    """The hold a producer declares before any criterion work: ``hold`` with its typed reason, and the park key to record once."""

    hold: bool
    reason: str
    pr: str
    ticket: str
    title: str
    park: str | None


def declare_row_hold(
    pr: str,
    ticket: str,
    title: str,
    draft: bool,
    umbrella_tickets: Collection[str],
    *,
    parked: Mapping[str, str],
    now: str,
) -> RowHold:
    """A hold for an open draft (``draft-held``, checked first) or a title naming an umbrella ticket (``umbrella-title``).

    ``park`` is recorded once per 24 hours through ``declare_or_park``; a non-draft, non-umbrella change holds nothing.
    """
    reason = ""
    if draft:
        reason = HOLD_REASON_DRAFT
    elif umbrella_tickets and (
        ticket in umbrella_tickets
        or any(t in umbrella_tickets for t in _TITLE_TICKET.findall(title))
    ):
        reason = HOLD_REASON_UMBRELLA
    if not reason:
        return RowHold(False, "", pr, ticket, title, None)
    _, key = declare_or_park(
        ticket, pr, reason, SiteDecision("park", "", reason), parked=parked, now=now
    )
    return RowHold(True, reason, pr, ticket, title, key)
