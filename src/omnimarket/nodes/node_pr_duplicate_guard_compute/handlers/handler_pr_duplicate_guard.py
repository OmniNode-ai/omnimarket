# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One fix, one pull request: refuse shared intent, never line proximity alone.

The fold reads nothing. The caller supplies the new pull request (its branch, title, body and what its
diff changes), the open pull requests of the same repository with what each changes (the PR watcher's
records plus a ``git diff -U0`` against the merge base) and the rolling ledger text. It answers ``adopt``
when any of these holds, naming the pull request to take over:

- ``branch``: a pull request is already open from this branch;
- ``lines``: overlapping existing lines or the same added file, and the same change by the share rule: one
  share over all the changed lines of both diffs, added and removed together, less the removed lines a deployment
  declares shared catalog lines for that path (a path glob and a line pattern per repository, in its overlay beside
  ``generated_paths``); at least ``config.intent.min_same_ticket_similarity`` alike under a shared ticket,
  ``config.intent.min_same_change_similarity`` otherwise (a shared ticket alone, with changed lines that share
  almost nothing, is one ticket over many pull requests); proximity with different intent supplies only a note;
- ``files_and_title``: it changes the same file and its title shares four distinctive words with the new
  one (two pull requests in a second repository added one dispatch on 2026-10-30);
- ``cause_cited``: its title (a fix title) or a ``Fix-Check:`` / ``Fix-Cause:`` body line cites a check or
  cause the new pull request is for, taken from the lane's own CLAIM ``cause=`` cell, the caller's ``cause``
  or the new body's markers;
- ``claim``: another lane's live CLAIM carries the same ``cause=`` cell.

Files that say nothing about a shared fix never count: the generic ones every change touches (a lock file, the
ledger) and the ones a repository regenerates in every pull request of a kind (the count rows of a rendered
plan index). Neither list is code: the generic ones are ``config.generic_paths`` in this node's
``contract.yaml``, and the per-repository generated ones are the request's ``generated_paths``, which the
snapshot effect reads from the deployment overlay (private repositories are named only there). Overlap in an
authored file needs shared intent. Stack ancestors and descendants are skipped, and the caller reads the new
branch's diff from the newest open pull request head it contains, so ``judged_commits`` are the branch's own. The
answer names them: ``judged_commits`` in the JSON, ``Judged N commits`` in the message. A draft without a live
owner CLAIM supplies evidence-only notes for lines, title and cause; the same head branch still refuses. The
asking lane's own CLAIM never makes it the owner of another open draft.

Two pull requests on the same file that change different lines, with unrelated titles, are not duplicates:
they pass, and the overlap is reported in ``notes``. A pull request whose diff was not read passes on its
diff and is listed in ``unread``; the other evidence still applies to it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import yaml

from omnimarket.handlers.rules_ledger_claims import claim_lane, live_claims
from omnimarket.models.model_pr_duplicate_guard import (
    EnumDuplicateEvidence,
    EnumReplacesRefusal,
    ModelDuplicateEvidence,
    ModelDuplicateGuardConfig,
    ModelDuplicateGuardRules,
    ModelFileTouch,
    ModelOpenPr,
    ModelPrDuplicateGuardRequest,
    ModelPrDuplicateGuardResult,
    ModelPrTouch,
    ModelReplacedPrFacts,
    ModelReplacesRefusal,
    ModelSetAsideOverlap,
)
from omnimarket.models.test_side_paths import is_test_record_path

NODE_ROOT: Final[Path] = Path(__file__).resolve().parents[1]
#: A CLAIM's lane is live this long after its last ledger row (the same bar every cause reader uses).
CLAIM_LIVE_HOURS: Final[float] = 0.75
#: Distinctive title words two pull requests on one file must share to count as one change, and the share
#: of the shorter title's words they must make up.
SHARED_WORDS_NEEDED: Final[int] = 4
SHARED_WORDS_SHARE: Final[float] = 0.5
#: Notes name this many same-file overlaps; the rest are counted.
NOTES_SHOWN: Final[int] = 5
#: A note names this many overlapping places of one pull request; the rest are counted.
HITS_SHOWN: Final[int] = 3
#: How strongly each kind says the fix is already owned; the pull request to adopt comes from the strongest.
_STRENGTH: Final[dict[EnumDuplicateEvidence, int]] = {
    EnumDuplicateEvidence.BRANCH: 0,
    EnumDuplicateEvidence.LINES: 1,
    EnumDuplicateEvidence.CAUSE_CITED: 2,
    EnumDuplicateEvidence.CLAIM: 3,
    EnumDuplicateEvidence.FILES_AND_TITLE: 4,
}
_STOP_WORDS: Final[frozenset[str]] = frozenset(
    [
        "fix",
        "fixes",
        "follow",
        "follows",
        "check",
        "checks",
        "test",
        "tests",
        "with",
        "from",
        "that",
        "this",
        "name",
        "names",
        "file",
        "files",
        "line",
        "lines",
        "when",
        "what",
        "into",
        "node",
        "nodes",
        "lane",
        "lanes",
        "now",
        "hold",
        "holds",
        "add",
        "adds",
        "added",
        "make",
        "makes",
        "remove",
        "removes",
        "move",
        "moves",
        "rename",
        "renames",
        "runs",
        "uses",
        "read",
        "reads",
        "gets",
        "keeps",
        "again",
        "also",
        "only",
        "more",
        "than",
        "then",
        "them",
        "they",
        "have",
        "been",
        "which",
        "after",
        "before",
        "wrongly",
    ]
)
_WORD = re.compile(r"[a-z][a-z0-9_]{3,}")
_SPELLING = re.compile(r"[\s_-]+")
_MARKER_CHECK = re.compile(r"^Fix-Check:[ \t]*(.+)$", re.M | re.I)
_MARKER_CAUSE = re.compile(r"^Fix-Cause:[ \t]*(.+)$", re.M | re.I)
_PR_REF = re.compile(r"([A-Za-z0-9_.-]+)#([1-9][0-9]*)")


def canonical(name: str) -> str:
    """A check name in the one spelling it is compared in: case folded, runs of spaces, underscores and hyphens one space."""
    return _SPELLING.sub(" ", _TICKET.sub("", str(name)).casefold()).strip()


def _short(repo: str) -> str:
    return repo.strip().split("/")[-1].casefold()


def load_generic_paths() -> tuple[str, ...]:
    """The files every change touches, from this node's ``contract.yaml``."""
    return load_config().generic_paths


def load_config() -> ModelDuplicateGuardConfig:
    """Validated configuration from this node's contract."""
    contract: dict[str, Any] = yaml.safe_load(
        (NODE_ROOT / "contract.yaml").read_text(encoding="utf-8")
    )
    return ModelDuplicateGuardConfig.model_validate(contract["config"])


_CONFIG = load_config()
_INTENT = _CONFIG.intent
_REPORT = _CONFIG.report
_TICKET_WORD = re.compile(rf"\b(?:{_INTENT.ticket_pattern})\b", re.I)
_TICKET = re.compile(
    rf"\s*\(\s*{_TICKET_WORD.pattern}\s*\)|{_TICKET_WORD.pattern}", re.I
)
_FIXISH = re.compile(
    rf"^(?:(?:hot)?fix|repair|correct|refresh)\b|^{_TICKET_WORD.pattern}\s*:", re.I
)


def tickets(*texts: str) -> set[str]:
    """All ticket matches, in their canonical uppercase spelling."""
    return {m.group().upper() for text in texts for m in _TICKET_WORD.finditer(text)}


def distinctive_words(title: str) -> frozenset[str]:
    return frozenset(
        w
        for w in _WORD.findall(_TICKET.sub("", title).casefold())
        if w not in _STOP_WORDS
    )


def cells(row: str) -> dict[str, str]:
    """``key=value`` cells of one ledger row, split on the pipe. A later cell of the same key does not replace the first."""
    out: dict[str, str] = {}
    for cell in row.split("\n", 1)[0].split("|"):
        key, sep, value = cell.strip().partition("=")
        if sep and key and " " not in key:
            out.setdefault(key, value.strip())
    return out


def cause_of(row: str) -> tuple[str, str] | None:
    """The (repo, check) of a row's ``cause=<repo>:<check>`` cell, or None."""
    cause = cells(row).get("cause")
    if not cause:
        return None
    repo, sep, check = cause.partition(":")
    return (_short(repo), canonical(check)) if sep and canonical(check) else None


def _parse_cause_argument(cause: str, repo: str) -> tuple[str, str] | None:
    head, sep, tail = cause.partition(":")
    pair = (_short(head), canonical(tail)) if sep else (repo, canonical(cause))
    return pair if pair[1] else None


def _is_model_file(path: str) -> bool:
    return "/models/" in path and path.endswith(".py")


def _is_model_companion(path: str) -> bool:
    """A file a model change carries with it: its ticket contract, its tests and its test timings."""
    return (
        (path.startswith("contracts/") and path.endswith(".yaml"))
        or is_test_record_path(path)
        or (path.startswith("tests/") and path.endswith(".py"))
    )


def _model_only(touch: ModelPrTouch | None) -> bool:
    """True when the change adds model files, with at most their contract, tests and timings: a shared type promoted on its own."""
    return (
        touch is not None
        and any(_is_model_file(f.path) for f in touch.files)
        and all(
            f.added and (_is_model_file(f.path) or _is_model_companion(f.path))
            for f in touch.files
        )
    )


def _byte_identical_added(new: ModelPrTouch, other: ModelPrTouch) -> set[str]:
    """Paths both diffs add with the same content (equal, non-empty digests of the added lines)."""
    theirs = {f.path: f for f in other.files}
    return {
        f.path
        for f in new.files
        if f.added
        and f.digest
        and (m := theirs.get(f.path)) is not None
        and m.added
        and m.digest == f.digest
    }


def _pr_ref(repo: str, number: int) -> str:
    return f"{repo}#{number}"


def overlap(
    new: ModelPrTouch,
    other: ModelPrTouch,
    rules: ModelDuplicateGuardRules,
    repo: str,
) -> tuple[list[str], list[str]]:
    """(same-line hits, shared files that are neither generic nor generated in ``repo``) between two diffs, each sorted."""
    lines, shared, _, _ = _overlap(new, other, rules, repo)
    return lines, shared


def _set_aside(
    match: ModelFileTouch, span: tuple[int, int], replaced: dict[str, str]
) -> tuple[str, ...] | None:
    """The commits of ``span`` when every one of them belongs to a replaced pull request, else None (the overlap counts)."""
    for part in match.attributed:
        if (part.start, part.end) == span:
            if part.commits and all(sha in replaced for sha in part.commits):
                return part.commits
            return None
    return None


def _overlap(
    new: ModelPrTouch,
    other: ModelPrTouch,
    rules: ModelDuplicateGuardRules,
    repo: str,
    replaced: dict[str, str] | None = None,
    pr_ref: str = "",
) -> tuple[list[str], list[str], set[str], list[ModelSetAsideOverlap]]:
    """(counted line hits, shared files, files with a counted hit, overlaps set aside as the replaced change's own).

    ``replaced`` maps the 12-character sha of each commit of a replaced closed change to its ``repo#n``. An overlap
    is set aside only when its hunk is attributed and every introducing commit is in that map; with no map nothing
    is ever set aside.
    """
    theirs: dict[str, ModelFileTouch] = {f.path: f for f in other.files}
    lines: list[str] = []
    shared: list[str] = []
    hit_paths: set[str] = set()
    aside: list[ModelSetAsideOverlap] = []
    for mine in new.files:
        match = theirs.get(mine.path)
        if match is None or rules.ignores(repo, mine.path):
            continue
        shared.append(mine.path)
        if mine.added and match.added:
            lines.append(f"{mine.path} (both add it)")
            hit_paths.add(mine.path)
            continue
        for a in mine.spans:
            counted: tuple[int, int] | None = None
            for b in match.spans:
                if not (a[0] <= b[1] and b[0] <= a[1]):
                    continue
                via = _set_aside(match, b, replaced) if replaced else None
                if via is None or not replaced:
                    counted = b
                    break
                owners = tuple(sorted({replaced[sha] for sha in via}))
                aside.append(
                    ModelSetAsideOverlap(
                        pr=pr_ref,
                        place=f"{mine.path}:{max(a[0], b[0])}",
                        commits=via,
                        replaced=owners,
                        why=(
                            f"every commit that introduced these lines ({', '.join(via)}) belongs to "
                            f"{', '.join(owners)}, which the node read as closed and not merged"
                        ),
                    )
                )
            if counted is not None:
                lines.append(f"{mine.path}:{max(a[0], counted[0])}")
                hit_paths.add(mine.path)
                break
    return sorted(lines), sorted(shared), hit_paths, aside


def _similarity(
    new: ModelPrTouch, other: ModelPrTouch, paths: set[str]
) -> float | None:
    """The one share of the changed lines two diffs have in common on ``paths``; None when either side has none.

    The share rule: one share over all the changed lines of both diffs, added and removed together, less the
    removed lines a deployment declares shared catalog lines for that path; the snapshot effect folds that into
    each file's ``digest``, so this function only counts. The bar is ``min_same_ticket_similarity`` under a shared
    ticket and ``min_same_change_similarity`` otherwise.
    """
    mine = {d for f in new.files if f.path in paths for d in f.digest}
    theirs = {d for f in other.files if f.path in paths for d in f.digest}
    if not (mine and theirs):
        return None
    return len(mine & theirs) / len(mine | theirs)


def _same_intent(shared_ticket: bool, similarity: float | None) -> bool:
    """One fix: the changes are alike enough (a shared ticket lowers the bar); unreadable digests leave a shared ticket to decide."""
    if similarity is None:
        return shared_ticket
    bar = (
        _INTENT.min_same_ticket_similarity
        if shared_ticket
        else _INTENT.min_same_change_similarity
    )
    return similarity >= bar


def _same_words(
    mine: frozenset[str], theirs: frozenset[str], shared: list[str]
) -> bool:
    smaller = min(len(mine), len(theirs))
    return (
        len(shared) >= SHARED_WORDS_NEEDED
        and smaller > 0
        and len(shared) / smaller >= SHARED_WORDS_SHARE
    )


def _wanted_causes(
    request: ModelPrDuplicateGuardRequest, repo: str, own_rows: list[str]
) -> set[tuple[str, str]]:
    wanted: set[tuple[str, str]] = set()
    for row in own_rows:
        pair = cause_of(row)
        if pair is not None and pair[0] == repo:
            wanted.add(pair)
    if request.cause:
        pair = _parse_cause_argument(request.cause, repo)
        if pair is not None:
            wanted.add(pair)
    for text in _MARKER_CHECK.findall(request.body):
        if canonical(text):
            wanted.add((repo, canonical(text)))
    for text in _MARKER_CAUSE.findall(request.body):
        pair = _parse_cause_argument(text.strip(), repo)
        if pair is not None:
            wanted.add(pair)
    return wanted


def _cites(title: str, check: str) -> bool:
    return (
        bool(_FIXISH.match(title.strip()))
        and re.search(rf"(?<![a-z0-9]){re.escape(check)}(?![a-z0-9])", canonical(title))
        is not None
    )


def _markers(pr: ModelOpenPr, repo: str) -> set[tuple[str, str]]:
    found = {
        (repo, canonical(t)) for t in _MARKER_CHECK.findall(pr.body) if canonical(t)
    }
    for text in _MARKER_CAUSE.findall(pr.body):
        pair = _parse_cause_argument(text.strip(), repo)
        if pair is not None:
            found.add(pair)
    return found


def _claim_prs(row: str, repo: str, open_numbers: set[int]) -> list[int]:
    found: list[int] = []
    cell = cells(row)
    for key in ("pr", "fix"):
        for name, number in _PR_REF.findall(cell.get(key, "")):
            if _short(name) == repo and int(number) in open_numbers:
                found.append(int(number))
    return sorted(set(found))


def _owned(pr: ModelOpenPr, repo: str, live: tuple[str, ...]) -> bool:
    if not pr.draft:
        return True
    intent = tickets(pr.head_ref, pr.title)
    for row in live:
        cell = cells(row)
        if cell.get("ticket", "").upper() in intent:
            return True
        for key in ("pr", "fix", "adopted"):
            if any(
                _short(name) == repo and int(number) == pr.number
                for name, number in _PR_REF.findall(cell.get(key, ""))
            ):
                return True
    return False


def _replaced(
    request: ModelPrDuplicateGuardRequest,
) -> tuple[dict[str, str], list[ModelReplacesRefusal]]:
    """(sha -> ``repo#n`` of each commit of a valid replaced change, a typed refusal per entry that is not valid).

    A ``replaces`` entry counts only when the node read it as a closed, unmerged pull request of this repository.
    """
    commits: dict[str, str] = {}
    refusals: list[ModelReplacesRefusal] = []
    for facts in request.replaced:
        ref = f"{facts.repo}#{facts.number}"
        reason, detail = _replaces_problem(request.repo, facts)
        if reason is not None:
            refusals.append(ModelReplacesRefusal(ref=ref, reason=reason, detail=detail))
            continue
        for sha in facts.commits:
            commits.setdefault(sha, ref)
    return commits, refusals


def _replaces_problem(
    repo: str, facts: ModelReplacedPrFacts
) -> tuple[EnumReplacesRefusal | None, str]:
    ref = f"{facts.repo}#{facts.number}"
    if facts.repo.casefold() != repo.casefold():
        return (
            EnumReplacesRefusal.OTHER_REPOSITORY,
            f"{ref} is not a pull request of {repo}; replaces names pull requests of the same repository",
        )
    if facts.state is None:
        return (
            EnumReplacesRefusal.UNREADABLE,
            f"the node could not read the state of {ref}, so it cannot say it was closed without merging",
        )
    if facts.state == "OPEN":
        return (
            EnumReplacesRefusal.STILL_OPEN,
            f"{ref} is still open: close it first, or adopt it instead of replacing it",
        )
    if facts.state == "MERGED" or facts.merged:
        return (
            EnumReplacesRefusal.MERGED,
            f"{ref} merged: its change is already in the base branch, there is nothing to replace",
        )
    if not facts.commits:
        return (
            EnumReplacesRefusal.NO_COMMITS,
            f"{ref} is closed and not merged but its commits could not be listed, so no overlap can be attributed to it",
        )
    return None, ""


class HandlerPrDuplicateGuard:
    """Fold one new pull request against the open ones and the live CLAIMs."""

    def __init__(self, generic_paths: tuple[str, ...] | None = None) -> None:
        self._generic_paths = (
            generic_paths if generic_paths is not None else load_generic_paths()
        )

    def handle(
        self, request: ModelPrDuplicateGuardRequest
    ) -> ModelPrDuplicateGuardResult:
        repo = _short(request.repo)
        rules = ModelDuplicateGuardRules(
            generic_paths=self._generic_paths,
            generated_paths=request.generated_paths,
        )
        evidence: list[ModelDuplicateEvidence] = []
        notes: list[str] = []
        unread: list[str] = []
        set_aside: list[ModelSetAsideOverlap] = []
        replaced, refusals = _replaced(request)
        if refusals:
            return ModelPrDuplicateGuardResult(
                state="replaces_refused",
                replaces_refusals=tuple(refusals),
                judged_commits=request.judged_commits,
                judged_base=request.judged_base,
                message=(
                    "replaces refused, no pull request opened: "
                    + "; ".join(r.detail for r in refusals)
                ),
            )
        open_numbers = {pr.number for pr in request.open_prs}
        live = live_claims(request.ledger_text, _utc(request.now), CLAIM_LIVE_HOURS)
        own_rows = [
            row for row in live if request.lane and claim_lane(row) == request.lane
        ]
        others = tuple(row for row in live if row not in own_rows)
        wanted = _wanted_causes(request, repo, own_rows)
        new_tickets = tickets(
            request.head_ref,
            request.title,
            *(cells(row).get("ticket", "") for row in own_rows),
        )
        new_words = distinctive_words(request.title)
        chain = {request.base} if request.base is not None else set()
        while True:
            parents = {pr.base for pr in request.open_prs if pr.head_ref in chain}
            if parents <= chain:
                break
            chain.update(parents)

        for pr in sorted(request.open_prs, key=lambda p: p.number):
            ref = _pr_ref(repo, pr.number)
            if pr.head_ref == request.head_ref:
                evidence.append(
                    ModelDuplicateEvidence(
                        kind=EnumDuplicateEvidence.BRANCH,
                        pr=ref,
                        detail=f"{ref} is already open from branch {request.head_ref}",
                    )
                )
                continue
            if pr.stacked or pr.head_ref in chain:
                continue  # a stack's own base or ancestor, or one stacked on this branch
            if request.base is not None and pr.base != request.base:
                continue
            start = len(evidence)
            hit = False
            if request.touch is not None and pr.touch is not None:
                lines, shared, hit_paths, aside = _overlap(
                    request.touch, pr.touch, rules, repo, replaced, ref
                )
                set_aside.extend(aside)
                promoted: list[str] = []
                if _model_only(request.touch):
                    same = _byte_identical_added(request.touch, pr.touch)
                    promoted = sorted(p for p in same if f"{p} (both add it)" in lines)
                    lines = [
                        entry
                        for entry in lines
                        if entry.removesuffix(" (both add it)") not in promoted
                    ]
                    if promoted:
                        notes.append(
                            f"{ref} also adds {', '.join(promoted)}, byte-identical: a model-only change lands the shared type ahead of it"
                        )
                if aside:
                    notes.append(
                        f"{ref} also changes {_hits([a.place for a in aside])}: set aside, {aside[0].why}"
                    )
                words = sorted(new_words & distinctive_words(pr.title))
                shared_ticket = bool(new_tickets & tickets(pr.head_ref, pr.title))
                same_intent = _same_intent(
                    shared_ticket, _similarity(request.touch, pr.touch, hit_paths)
                )
                if lines and not same_intent:
                    why = "same ticket" if shared_ticket else "other ticket"
                    notes.append(
                        f"{ref} also changes {_hits(lines)} but carries a different intent ({why}, different change): not the same fix"
                    )
                if lines and same_intent:
                    hit = True
                    evidence.append(
                        ModelDuplicateEvidence(
                            kind=EnumDuplicateEvidence.LINES,
                            pr=ref,
                            detail=f"{ref} changes the same lines: {', '.join(lines)}",
                        )
                    )
                elif shared and _same_words(
                    new_words, distinctive_words(pr.title), words
                ):
                    hit = True
                    evidence.append(
                        ModelDuplicateEvidence(
                            kind=EnumDuplicateEvidence.FILES_AND_TITLE,
                            pr=ref,
                            detail=(
                                f"{ref} changes {', '.join(shared)} and its title shares "
                                f"{', '.join(words)}"
                            ),
                        )
                    )
                elif shared and not lines and not aside and not promoted:
                    notes.append(
                        f"{ref} also changes {', '.join(shared)}, on other lines and under an unrelated title: not the same fix"
                    )
            elif pr.touch is None:
                unread.append(ref)
            cited = (
                sorted({check for _, check in wanted if _cites(pr.title, check)})
                if not hit
                else []
            )
            marked = (
                sorted(check for _, check in wanted & _markers(pr, repo))
                if not hit
                else []
            )
            if cited or marked:
                names = ", ".join(cited or marked)
                evidence.append(
                    ModelDuplicateEvidence(
                        kind=EnumDuplicateEvidence.CAUSE_CITED,
                        pr=ref,
                        detail=f"{ref} cites the same check or cause: {names}",
                    )
                )
            if not _owned(pr, repo, others):
                notes.extend(
                    f"{ref} is a draft with no live owner CLAIM and {item.detail}: evidence only, adopt or supersede it, not a refusal"
                    for item in evidence[start:]
                )
                del evidence[start:]

        titled = _title_checks(request.title, live, repo)
        for row in live:
            lane = claim_lane(row)
            pair = cause_of(row)
            if lane is None or lane == request.lane or pair is None or pair[0] != repo:
                continue
            if (pair in wanted) or (pair[1] in titled):
                numbers = _claim_prs(row, repo, open_numbers)
                evidence.append(
                    ModelDuplicateEvidence(
                        kind=EnumDuplicateEvidence.CLAIM,
                        pr=_pr_ref(repo, numbers[0]) if numbers else None,
                        lane=lane,
                        detail=f"lane {lane} holds a live CLAIM with cause={repo}:{pair[1]}",
                    )
                )

        if not evidence:
            return ModelPrDuplicateGuardResult(
                state="clear",
                notes=_shown(notes),
                unread=tuple(unread),
                message=(
                    f"no open pull request or live CLAIM in {repo} covers this change. "
                    f"{_set_aside_text(set_aside)}{_judged_text(request)}"
                ),
                judged_commits=request.judged_commits,
                judged_base=request.judged_base,
                set_aside=tuple(set_aside),
            )
        ordered = sorted(
            evidence,
            key=lambda e: (
                _STRENGTH[e.kind],
                e.pr is None,
                int(e.pr.split("#")[1]) if e.pr else 0,
                e.lane or "",
            ),
        )
        adopt_pr = next((e.pr for e in ordered if e.pr), None)
        adopt_lane = next(
            (e.lane for e in ordered if e.lane and e.pr == adopt_pr), None
        ) or next((e.lane for e in ordered if e.lane), None)
        target = adopt_pr or (
            f"the CLAIM of lane {adopt_lane}" if adopt_lane else "the existing owner"
        )
        return ModelPrDuplicateGuardResult(
            state="adopt",
            adopt_pr=adopt_pr,
            adopt_lane=adopt_lane,
            evidence=tuple(ordered),
            notes=_shown(notes),
            unread=tuple(unread),
            judged_commits=request.judged_commits,
            judged_base=request.judged_base,
            set_aside=tuple(set_aside),
            message=(
                f"{target} already covers this change ({'; '.join(e.detail for e in ordered)}). "
                f"{_judged_text(request)} "
                "Open no second pull request: comment on it, rebase it or push to its branch, and say so on your STATUS row "
                f"(adopted={adopt_pr or target})."
            ),
        )


def _set_aside_text(set_aside: list[ModelSetAsideOverlap]) -> str:
    """One sentence naming the overlaps set aside as a replaced closed change's own, empty when none were."""
    if not set_aside:
        return ""
    owners = ", ".join(sorted({o for item in set_aside for o in item.replaced}))
    return (
        f"Set aside {len(set_aside)} overlap{'s' if len(set_aside) != 1 else ''} "
        f"({_hits([item.place for item in set_aside])}) introduced only by {owners}, closed and not merged. "
    )


def _judged_text(request: ModelPrDuplicateGuardRequest) -> str:
    """The commits the answer was judged on, as one sentence, capped at the contract's ``judged_commits_shown``."""
    commits = request.judged_commits
    if not commits:
        return "Judged: no commits read (the branch's commits were not listed)."
    shown = "; ".join(
        f"{c.sha} {c.subject}".rstrip() for c in commits[: _REPORT.judged_commits_shown]
    )
    more = len(commits) - _REPORT.judged_commits_shown
    if more > 0:
        shown = f"{shown}; and {more} more"
    start = request.judged_base or f"the base branch {request.base or ''}".rstrip()
    noun = "commit" if len(commits) == 1 else "commits"
    return f"Judged {len(commits)} {noun} after {start}: {shown}."


def _hits(lines: list[str]) -> str:
    shown = ", ".join(lines[:HITS_SHOWN])
    return (
        shown
        if len(lines) <= HITS_SHOWN
        else f"{shown} and {len(lines) - HITS_SHOWN} more"
    )


def _shown(notes: list[str]) -> tuple[str, ...]:
    if len(notes) <= NOTES_SHOWN:
        return tuple(notes)
    return (
        *notes[:NOTES_SHOWN],
        f"{len(notes) - NOTES_SHOWN} more notes about open pull requests",
    )


def _title_checks(title: str, live: tuple[str, ...], repo: str) -> set[str]:
    """Checks of other lanes' live cause CLAIMs in this repo that a fix title cites."""
    found: set[str] = set()
    for row in live:
        pair = cause_of(row)
        if pair is not None and pair[0] == repo and _cites(title, pair[1]):
            found.add(pair[1])
    return found


def _utc(stamp: datetime) -> datetime:
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)
