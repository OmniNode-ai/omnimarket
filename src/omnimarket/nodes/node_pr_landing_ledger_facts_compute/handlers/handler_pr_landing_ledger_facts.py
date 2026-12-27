# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller's ledger facts that need only the ledger rows.

``HandlerPrLandingLedgerFacts.handle(ModelLandingLedgerRows) -> ModelLandingLedgerFacts`` (definition-B).
It derives, from rows already parsed:

* ``fixer_hold``: the repos (or ``all``) named by a HOLD row with ``scope=fixer`` that no RELEASE row
  (``re=<its id>``) lifted and whose ``until=`` has not passed;
* ``cause_owners``: the lanes that own a shared red cause: an open CLAIM that names the cause (a
  ``cause=`` cell, or ``check=`` with ``repo=``), whose lane wrote a row in the last 45 minutes and is
  not a dispatcher or the controller's own relay;
* ``cause_releases``: RELEASE rows with ``cause=<cause key>``;
* ``cause_fixes``: the fix PRs an open cause CLAIM declares in a ``fix=`` cell;
* ``lab_passes``: every head a lab proof PASS readback recorded for a PR;
* ``review``: each PR's new-work mark, and the review verdicts an accepted reviewer lane recorded, each with the
  findings its STATUS row lists (the finding cell grammar is on ``review_facts``);
* ``binding_verdicts``: each PR's accepting and refusing verdicts on a binding at a head (the row shapes are on
  ``binding_verdicts``);
* ``drain_lane``: the live repo drain lane, the newest open ``repo-drains-*`` CLAIM whose lane wrote a
  row in the last 45 minutes.

An open CLAIM is one no TERMINAL of its lane, ``closes-claim=``, ``supersedes-claim=`` or RELEASE
``re=`` row after it ended. Owners, holds and merge-order waits per PR are not derived here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Final

from pydantic import ValidationError

from omnimarket.handlers.work_ledger_fixer_holds import (
    fixer_hold_reasons,
    fixer_hold_released_prs,
    fixer_holds_unapplied,
)
from omnimarket.models.landing_decision import (
    ModelLandingCauseOwner,
    ModelLandingCauseRelease,
)
from omnimarket.models.model_landing_binding_verdict import (
    BINDING_PATTERN,
    EnumBindingVerdict,
    ModelLandingBindingVerdictRow,
)
from omnimarket.models.model_landing_review import (
    EnumReviewVerdict,
    ModelLandingReviewFacts,
    ModelLandingReviewFinding,
    ModelLandingReviewVerdictRow,
)
from omnimarket.nodes.node_pr_landing_ledger_facts_compute.models.model_landing_ledger_facts import (
    ModelLandingCauseFix,
    ModelLandingCauseOwnerSkipped,
    ModelLandingFixerHoldUnapplied,
    ModelLandingLedgerFacts,
    ModelLandingLedgerRow,
    ModelLandingLedgerRows,
)

FIXER_SCOPE: Final[str] = "fixer"
OWNER: Final[str] = "OmniNode-ai"
LIVE_AFTER: Final[timedelta] = timedelta(minutes=45)
STAMP: Final[str] = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?Z"
STAMP_RE: Final = re.compile(rf"^{STAMP}$")
FIELD: Final[str] = r"(?:^|[\s|])"
CLOSES_RE: Final = re.compile(r"closes[-_]claim=([^|]*)", re.I)
SUPERSEDES_RE: Final = re.compile(r"supersedes[-_]claim=([^|]*)", re.I)
RE_EXACT_RE: Final = re.compile(FIELD + r"re=(" + STAMP + r")(?=[\s|]|$)")
CLAIM_LANE_RE: Final = re.compile(FIELD + r"claim-lane=`?([^\s|;,()`]+)")
DISPATCHER_FIELD_RE: Final = re.compile(
    r"(?:^|[\s|;(])(?:parent|drain|landing-identity)=`?([A-Za-z][\w.-]*[\w])(?![\w:])"
)
RELAY_LANE_RE: Final = re.compile(r"^landing-(?:cause-)?L\d+$")
DRAIN_LANE_RE: Final = re.compile(r"^repo-drains-[\w.-]+$")
CAUSE_KEY_RE: Final = re.compile(
    r"^cause:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+:[0-9a-f]{12}$"
)
FIX_TOKEN_RE: Final = re.compile(r"(?:OmniNode-ai/)?([A-Za-z0-9_.-]+)#(\d+)")
PR_REF_RE: Final = re.compile(r"([A-Za-z0-9_.-]+)#(\d+)")
REVIEW_HEAD_RE: Final = re.compile(r"[0-9a-f]{40}")
FINDING_LINE_RE: Final = re.compile(r"([^:\s]+):(\d+):(.+)")
BINDING_RE: Final = re.compile(BINDING_PATTERN)
# The sentence an acceptance lane opens its message with: "AC7 NOT accepted. <repo>#<n> head=<40 hex>".
REFUSAL_SENTENCE_RE: Final = re.compile(
    r"(AC\d+) NOT accepted\. (?:OmniNode-ai/)?([A-Za-z0-9_.-]+#\d+) head=([0-9a-f]{40})(?![0-9a-f])"
)
KEY_VALUE_CELL_RE: Final = re.compile(r"[A-Za-z_][\w-]*=")
# The pool readback writes ten-character heads (or a full SHA), including each member of a group.
LAB_PASS_MEMBER_RE: Final = re.compile(
    r"(?:^| \+ )(?P<pr>[A-Za-z0-9_.-]+#\d+) head (?P<head>[0-9a-f]{10,40})(?= \+ | on )"
)
LAB_PASS_PREFIX: Final[str] = "LAB PROOF PASS: "


def unquote(value: str) -> str:
    """``value`` as a quoted lane wrote it: one that opens with a straight quote ends at the matching quote, and what
    follows is free text, not the value (``"a b" read the logs`` is ``a b``). A CLAIM wrote
    ``cause="omnibase_infra:Hostile Review Thread Gate" read failing runs ...`` and the quote was taken as part of the
    repository. A value whose quote never closes is kept as written."""
    v = value.strip()
    if v[:1] in ('"', "'"):
        end = v.find(v[0], 1)
        if end > 0:
            return v[1:end].strip()
    return v


def cell(text: str, name: str) -> str:
    """The value of the first pipe cell ``name=<value>`` on a row's first line, or ''; a quoted value is its inner text."""
    for part in str(text).split("\n", 1)[0].split("|"):
        part = part.strip().strip("`")
        if part.startswith(name + "="):
            return unquote(part[len(name) + 1 :])
    return ""


def cells(text: str, name: str) -> list[str]:
    """Every value of the pipe cell ``name=<value>`` on a row's first line, in order; a quoted value is its inner text."""
    out: list[str] = []
    for part in str(text).split("\n", 1)[0].split("|"):
        part = part.strip().strip("`")
        if part.startswith(name + "="):
            out.append(unquote(part[len(name) + 1 :]))
    return out


def parse_finding(value: str) -> ModelLandingReviewFinding | None:
    """One ``finding=`` cell value as a finding, or None when it does not parse (see ``review_facts``)."""
    kind, _, rest = value.partition(":")
    rest = rest.strip()
    if not rest:
        return None
    if kind == "check":
        return ModelLandingReviewFinding(
            summary=f"failing check {rest}", failing_check=rest
        )
    if kind == "other":
        return ModelLandingReviewFinding(summary=rest)
    if kind == "line":
        match = FINDING_LINE_RE.fullmatch(rest)
        if match is None or int(match[2]) < 1 or not match[3].strip():
            return None
        defect = match[3].strip()
        return ModelLandingReviewFinding(
            summary=f"{match[1]}:{match[2]} {defect}",
            file=match[1],
            line=int(match[2]),
            defect=defect,
        )
    return None


def row_findings(text: str) -> tuple[ModelLandingReviewFinding, ...]:
    """The findings a STATUS row lists; none at all when any of its ``finding=`` cells does not parse."""
    found = [parse_finding(v) for v in cells(text, "finding")]
    if any(f is None for f in found):
        return ()
    return tuple(f for f in found if f is not None)


@lru_cache(maxsize=65536)
def _parse_stamp(text: str) -> datetime:
    fmt = "%Y-%m-%dT%H:%M:%SZ" if text.count(":") == 2 else "%Y-%m-%dT%H:%MZ"
    return datetime.strptime(text, fmt).replace(tzinfo=UTC)


def _stamp(value: str) -> datetime | None:
    value = value.strip()
    return _parse_stamp(value) if STAMP_RE.match(value) else None


def _closed_lanes(row: ModelLandingLedgerRow) -> set[str]:
    """The lanes a closing row closes: its claim-lane= lanes, else its own lane."""
    acting_for = {m.group(1) for m in CLAIM_LANE_RE.finditer(row.text)}
    return acting_for or ({row.lane} if row.lane else set())


def open_claims(
    rows: tuple[ModelLandingLedgerRow, ...], horizon: datetime
) -> list[tuple[int, ModelLandingLedgerRow]]:
    """The open CLAIM rows with their position in ``rows``, in ledger order."""
    last_lane_close: dict[str, int] = {}
    by_closes: dict[str, list[tuple[int, ModelLandingLedgerRow]]] = {}
    by_supersedes: dict[str, int] = {}
    by_release: dict[str, int] = {}
    claims_at: dict[str, int] = {}
    for pos, r in enumerate(rows):
        if r.rtype == "CLAIM":
            claims_at[r.ts] = claims_at.get(r.ts, 0) + 1
        if r.rtype == "TERMINAL":
            for lane in _closed_lanes(r):
                last_lane_close[lane] = max(last_lane_close.get(lane, -1), pos)
        for m in CLOSES_RE.finditer(r.text):
            for ts in re.findall(STAMP, m.group(1)):
                by_closes.setdefault(ts, []).append((pos, r))
            lm = re.match(r"\s*lane=([^\s|]+)", m.group(1))
            if lm:
                last_lane_close[lm.group(1)] = max(
                    last_lane_close.get(lm.group(1), -1), pos
                )
        if r.rtype == "CLAIM":
            for m in SUPERSEDES_RE.finditer(r.text):
                for ts in re.findall(STAMP, m.group(1)):
                    by_supersedes[ts] = max(by_supersedes.get(ts, -1), pos)
        if r.rtype == "RELEASE":
            released = RE_EXACT_RE.search(r.text)
            if released:
                by_release[released.group(1)] = max(
                    by_release.get(released.group(1), -1), pos
                )
    result: list[tuple[int, ModelLandingLedgerRow]] = []
    for pos, c in enumerate(rows):
        if c.rtype != "CLAIM" or _parse_stamp(c.ts) < horizon:
            continue
        if c.lane and last_lane_close.get(c.lane, -1) > pos:
            continue
        if by_supersedes.get(c.ts, -1) > pos or by_release.get(c.ts, -1) > pos:
            continue
        hits = [r for p, r in by_closes.get(c.ts, []) if p > pos]
        if any(
            c.lane in _closed_lanes(r)
            or f"{c.ts}-{c.lane}" in r.text
            or claims_at.get(c.ts) == 1
            for r in hits
        ):
            continue
        result.append((pos, c))
    return result


def dispatcher_lanes(rows: Iterable[ModelLandingLedgerRow]) -> set[str]:
    """Lanes some CLAIM names as its parent=, drain= or landing-identity=; they work no PR themselves."""
    found: set[str] = set()
    for r in rows:
        if r.rtype != "CLAIM":
            continue
        for m in DISPATCHER_FIELD_RE.finditer(r.text.split("\n", 1)[0]):
            if not re.match(r"OMN-\d", m.group(1)):
                found.add(m.group(1))
    return found


def last_rows(rows: Iterable[ModelLandingLedgerRow]) -> dict[str, str]:
    """lane -> the stamp of its newest row in the window (the liveness clock)."""
    found: dict[str, str] = {}
    for r in rows:
        if r.lane and r.ts > found.get(r.lane, ""):
            found[r.lane] = r.ts
    return found


def fixer_holds(rows: Iterable[ModelLandingLedgerRow], now: datetime) -> list[str]:
    return sorted(fixer_hold_reasons(rows, now))


def _owner_repo(repo: str) -> str:
    repo = repo.strip()
    return repo if "/" in repo else f"{OWNER}/{repo}"


def cause_owners(
    claims: Iterable[ModelLandingLedgerRow],
    last_row: dict[str, str],
    dispatchers: Iterable[str],
    now: datetime,
) -> list[ModelLandingCauseOwner]:
    """The live lanes that own a shared cause. ``cause=`` is a cause key, or ``<repo>:<check>``. An owner the model
    refuses is left out; ``split_cause_owners`` also reports it."""
    return split_cause_owners(claims, last_row, dispatchers, now)[0]


def split_cause_owners(
    claims: Iterable[ModelLandingLedgerRow],
    last_row: dict[str, str],
    dispatchers: Iterable[str],
    now: datetime,
) -> tuple[list[ModelLandingCauseOwner], list[ModelLandingCauseOwnerSkipped]]:
    """The cause owners, and the CLAIMs whose owner ``ModelLandingCauseOwner`` refuses (never raised: one malformed
    CLAIM would otherwise stop the whole landing decision, 2026-10-30T11:32:03Z)."""
    skip = set(dispatchers)
    out: list[tuple[dict[str, str | None], str]] = []
    for c in claims:
        lane = str(c.lane or "")
        cause, check, repo = (
            cell(c.text, "cause"),
            cell(c.text, "check"),
            cell(c.text, "repo"),
        )
        if (
            not lane
            or lane in skip
            or RELAY_LANE_RE.match(lane)
            or cell(c.text, "relay") == "landing-controller"
        ):
            continue
        if not cause and not (check and repo):
            continue  # a per-PR or general CLAIM never owns a cause
        last = _stamp(last_row.get(lane, "") or c.ts)
        if last is None or now - last > LIVE_AFTER:
            continue
        key = cause if CAUSE_KEY_RE.match(cause) else None
        if key:
            repo = key[len("cause:") :].rsplit(":", 1)[0]
        elif cause and not check and ":" in cause:
            repo, check = cause.split(":", 1)
        if not repo or not (key or check):
            continue
        owner = {
            "lane": lane,
            "repo": _owner_repo(repo),
            "check": check.strip() or None,
            "cause": key,
        }
        out.append((owner, c.ts))
    out.sort(
        key=lambda item: (
            item[0]["lane"] or "",
            item[0]["repo"] or "",
            item[0]["check"] or "",
            item[0]["cause"] or "",
        )
    )
    owners: list[ModelLandingCauseOwner] = []
    skipped: list[ModelLandingCauseOwnerSkipped] = []
    for o, claim_ts in out:
        try:
            owners.append(ModelLandingCauseOwner.model_validate(o))
        except ValidationError as exc:
            first = exc.errors()[0]
            skipped.append(
                ModelLandingCauseOwnerSkipped(
                    lane=o["lane"] or "",
                    claim=claim_ts,
                    reason=f"{'.'.join(str(p) for p in first['loc'])}: {first['msg']} (input {first['input']!r})",
                )
            )
    return owners, skipped


def cause_fixes(claims: Iterable[ModelLandingLedgerRow]) -> list[ModelLandingCauseFix]:
    """Declared fixes on open cause CLAIMs; ``pr=`` names sufferers, never fixes."""
    out: dict[str, ModelLandingCauseFix] = {}
    for c in claims:
        if c.rtype != "CLAIM":
            continue
        cause, check, repo = (
            cell(c.text, "cause"),
            cell(c.text, "check"),
            cell(c.text, "repo"),
        )
        if not cause and not (check and repo):
            continue
        for token in cell(c.text, "fix").split(","):
            m = FIX_TOKEN_RE.fullmatch(token.strip())
            if m:
                short = f"{m[1]}#{m[2]}"
                out.setdefault(
                    short,
                    ModelLandingCauseFix(
                        pr=short,
                        lane=str(c.lane or ""),
                        cause=cause or f"{repo}:{check}",
                    ),
                )
    return [out[short] for short in sorted(out)]


def cause_releases(
    rows: Iterable[ModelLandingLedgerRow],
) -> list[ModelLandingCauseRelease]:
    """RELEASE rows naming a parked cause (``cause=<cause key>``)."""
    out = [
        {"cause": cell(r.text, "cause"), "at": r.ts}
        for r in rows
        if r.rtype == "RELEASE"
        and CAUSE_KEY_RE.match(cell(r.text, "cause"))
        and _stamp(r.ts) is not None
    ]
    out.sort(key=lambda o: (o["cause"], o["at"]))
    return [ModelLandingCauseRelease.model_validate(o) for o in out]


def lab_passes(rows: Iterable[ModelLandingLedgerRow]) -> dict[str, tuple[str, ...]]:
    """RELEASE rows with result=PASS, bound to each repo, PR and head; no expiry."""
    out: dict[str, set[str]] = {}
    for row in rows:
        if row.rtype != "RELEASE" or cell(row.text, "result") != "PASS":
            continue
        for part in row.text.split("\n", 1)[0].split("|"):
            part = part.strip()
            if not part.startswith(LAB_PASS_PREFIX):
                continue
            for match in LAB_PASS_MEMBER_RE.finditer(part[len(LAB_PASS_PREFIX) :]):
                out.setdefault(match["pr"], set()).add(match["head"])
    return {short: tuple(sorted(heads)) for short, heads in sorted(out.items())}


def review_facts(
    rows: Iterable[ModelLandingLedgerRow],
    now: datetime,
    lane_prefixes: tuple[str, ...],
    engines: tuple[str, ...],
) -> dict[str, ModelLandingReviewFacts]:
    """The review fact of each PR a STATUS row speaks of: the new-work marks any row gives, and the
    verdicts the reviewer lanes record for a head. A verdict row from a lane that is not an accepted
    reviewer (``lane_prefixes``), or names an engine outside ``engines``, is ignored.

    A verdict row also carries the findings its STATUS row lists, as repeatable ``finding=`` pipe cells:

    * ``finding=check:<name>``: a failing check by its name (blocking);
    * ``finding=line:<file>:<n>:<defect>``: a cited code line, ``n`` at least 1, with its defect (blocking);
    * ``finding=other:<text>``: any other finding, such as a request for ``installed=`` or ``observed=`` proof
      (advisory).

    A file holds no colon or space, and a defect or text holds no pipe (it would end the cell). A cell that does not
    parse reads as no finding, and a row with any such cell carries no findings at all: its CHANGES_NEEDED verdict
    then keeps holding, because no listed finding means nothing to pass on. The cells are written by the reviewer
    lanes; this deriver only reads them."""
    new_work: set[str] = set()
    verdicts: dict[str, list[ModelLandingReviewVerdictRow]] = {}
    for row in rows:
        if row.rtype != "STATUS":
            continue
        stamp = _stamp(row.ts)
        if stamp is None or stamp > now:
            continue
        ref = PR_REF_RE.fullmatch(cell(row.text, "pr").removeprefix(f"{OWNER}/"))
        if ref is None:
            continue
        pr = f"{ref[1]}#{ref[2]}"
        if cell(row.text, "work_kind") == "new_work":
            new_work.add(pr)
        head = cell(row.text, "head")
        verdict = cell(row.text, "verdict").upper().replace("-", "_")
        if (
            cell(row.text, "review").lower() in engines
            and row.lane is not None
            and row.lane.startswith(lane_prefixes)
            and REVIEW_HEAD_RE.fullmatch(head) is not None
            and verdict in ("CLEAN", "CHANGES_NEEDED")
        ):
            verdicts.setdefault(pr, []).append(
                ModelLandingReviewVerdictRow(
                    head_sha=head,
                    verdict=EnumReviewVerdict[verdict],
                    at=stamp,
                    findings=row_findings(row.text),
                )
            )
    return {
        pr: ModelLandingReviewFacts(
            new_work=pr in new_work, verdicts=tuple(verdicts.get(pr, ()))
        )
        for pr in sorted(new_work | verdicts.keys())
    }


def message_text(text: str) -> str:
    """The row's free text: its first pipe cell, after the stamp and type, that is no ``name=value`` cell."""
    for part in text.split("\n", 1)[0].split("|")[2:]:
        part = part.strip()
        if part and not KEY_VALUE_CELL_RE.match(part):
            return part
    return ""


def binding_verdict(
    text: str, at: datetime
) -> tuple[str, ModelLandingBindingVerdictRow] | None:
    """The ``repo#n`` and verdict one row records, or None when it records none."""
    verdict = cell(text, "verdict").lower()
    if verdict in (EnumBindingVerdict.ACCEPTED, EnumBindingVerdict.REFUSED):
        pr = cell(text, "pr").removeprefix(f"{OWNER}/")
        head = cell(text, "head")
        binding = cell(text, "binding").upper()
    else:
        said = REFUSAL_SENTENCE_RE.match(message_text(text))
        if said is None:
            return None
        binding, pr, head = said[1], said[2], said[3]
        verdict = EnumBindingVerdict.REFUSED
    if not (
        PR_REF_RE.fullmatch(pr)
        and REVIEW_HEAD_RE.fullmatch(head)
        and BINDING_RE.fullmatch(binding)
    ):
        return None
    return pr, ModelLandingBindingVerdictRow(
        head_sha=head,
        binding=binding,
        verdict=EnumBindingVerdict(verdict),
        at=at,
    )


def binding_verdicts(
    rows: Iterable[ModelLandingLedgerRow], now: datetime
) -> dict[str, tuple[ModelLandingBindingVerdictRow, ...]]:
    """The binding verdicts MSG and STATUS rows of any lane record, per ``repo#n``, in ledger order.

    A row records one in either of two shapes:

    * the typed cells ``pr=<repo>#<n> | head=<40 hex> | binding=AC<n> | verdict=accepted|refused``;
    * a message text that opens ``AC<n> NOT accepted. <repo>#<n> head=<40 hex>``. This shape only refuses:
      free text can hold a head and never release one.

    A row that quotes the sentence further into its text records nothing."""
    out: dict[str, list[ModelLandingBindingVerdictRow]] = {}
    for row in rows:
        if row.rtype not in ("MSG", "STATUS"):
            continue
        stamp = _stamp(row.ts)
        if stamp is None or stamp > now:
            continue
        found = binding_verdict(row.text, stamp)
        if found is not None:
            out.setdefault(found[0], []).append(found[1])
    return {pr: tuple(out[pr]) for pr in sorted(out)}


def live_drain_lane(
    claims: Iterable[ModelLandingLedgerRow], last_row: dict[str, str], now: datetime
) -> str:
    """The newest open CLAIM whose lane is ``repo-drains-*`` and wrote a row in the last 45 minutes."""
    best: tuple[str, str] | None = None
    for c in claims:
        lane = c.lane or ""
        stamp = last_row.get(lane, "")
        if not DRAIN_LANE_RE.match(lane) or not STAMP_RE.match(stamp):
            continue
        if _parse_stamp(stamp) < now - LIVE_AFTER:
            continue
        if best is None or c.ts > best[0]:
            best = (c.ts, lane)
    return best[1] if best else ""


def derive_ledger_facts(request: ModelLandingLedgerRows) -> ModelLandingLedgerFacts:
    """The ledger facts of one tick from its rows."""
    now = request.now
    rows = request.rows
    horizon = now - timedelta(days=request.window_days)
    claims = [c for _, c in open_claims(rows, horizon)]
    last_row = last_rows(rows)
    history = [
        r
        for r in (*rows, *request.history_rows)
        if r.rtype == "RELEASE" and (s := _stamp(r.ts)) is not None and s <= now
    ]
    owners, owners_skipped = split_cause_owners(
        claims, last_row, dispatcher_lanes(rows), now
    )
    return ModelLandingLedgerFacts(
        rows_read=len(rows),
        fixer_hold=tuple(fixer_holds(rows, now)),
        fixer_hold_released_prs=tuple(fixer_hold_released_prs(rows, now, OWNER)),
        fixer_hold_unapplied=tuple(
            ModelLandingFixerHoldUnapplied(ts=ts, reason=reason)
            for ts, reason in fixer_holds_unapplied(rows, now)
        ),
        cause_owners=tuple(owners),
        cause_owners_skipped=tuple(owners_skipped),
        cause_releases=tuple(cause_releases(rows)),
        cause_fixes=tuple(cause_fixes(claims)),
        lab_passes=lab_passes(history),
        review=review_facts(
            (*request.history_rows, *rows),
            now,
            request.review_lane_prefixes,
            request.review_engines,
        ),
        binding_verdicts=binding_verdicts((*request.history_rows, *rows), now),
        drain_lane=live_drain_lane(claims, last_row, now),
    )


class HandlerPrLandingLedgerFacts:
    """The landing controller's ledger facts: pure definition-B compute over parsed ledger rows."""

    def handle(self, request: ModelLandingLedgerRows) -> ModelLandingLedgerFacts:
        return derive_ledger_facts(request)


__all__: list[str] = [
    "HandlerPrLandingLedgerFacts",
    "binding_verdicts",
    "cause_fixes",
    "cause_owners",
    "cause_releases",
    "derive_ledger_facts",
    "dispatcher_lanes",
    "fixer_holds",
    "lab_passes",
    "last_rows",
    "live_drain_lane",
    "open_claims",
    "review_facts",
    "split_cause_owners",
]
