# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Per-arm outcomes of the RSD adoption comparison, from ledger rows and the sources beside them (OMN-28005).

RULING 2026-12-20T23:26:29Z: new work runs the RSD process, a deterministic holdout of one ticket in five runs the
current process unchanged, and the two are measured. The lane brief writes ``arm=rsd``, ``arm=control`` or ``arm=none`` on the
lane's CLAIM; this node groups tickets by that cell, joins each ticket to its hand-off, lane-hours, pull requests, delegation
receipts and reopen read, and states the pre-registered primary outcome per arm with its counts. The current process before the
adoption is the baseline, read from the same rows. The node decides no arm: the arm is the lane brief's pure function, and a
CLAIM whose arm disagrees with its ticket number is only reported (``assignment_violations``).

Canonical definition-B shape ``handle(ModelRsdArmOutcomesRequest) -> ModelRsdArmOutcomesResult``. Pure: it reads no clock, file,
network or protocol; every window comes from ``config.rsd_arm`` of this node's contract. A source nobody read prints ``unread``
and is never zero.
"""

from __future__ import annotations

import re
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from datetime import UTC, date, datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    EnumComparisonState,
    EnumRsdArm,
    ModelArmReport,
    ModelBlockedOutcome,
    ModelComparison,
    ModelPrFact,
    ModelRsdArmOutcomesConfig,
    ModelRsdArmOutcomesRequest,
    ModelRsdArmOutcomesResult,
)

PRIMARY_OUTCOME = (
    "tickets merged with every required check green and no reopen in 7 days, per lane-hour "
    "(clean tickets / lane-hours of tickets first claimed at least 14 days ago, with n, the clean count and the lane-hours beside it)"
)
_UNREAD = "unread"
_RSD_CELLS = ("rsd-check", "rsd-build", "rsd-measure")
_ROW_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z) \| ([A-Z][A-Z-]*) \| (.*)$"
)
_CELL_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)=(.*)$", re.DOTALL)
_TICKET_RE = re.compile(r"OMN-([0-9]+)")
_REFUSED_RE = re.compile(r"handoff[ -]refused|NOT-READY", re.IGNORECASE)
_ARMS_IN_ORDER = (
    EnumRsdArm.BASELINE,
    EnumRsdArm.RSD,
    EnumRsdArm.CONTROL,
)
_LISTED_VIOLATIONS = 50


def _stamp(at: datetime | None) -> str:
    return _UNREAD if at is None else at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class _Row(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    at: AwareDatetime
    kind: str
    cells: dict[str, str]
    text: str

    def tickets(self) -> tuple[str, ...]:
        raw = self.cells.get("tickets") or self.cells.get("ticket", "")
        return tuple(
            t for t in (c.strip() for c in raw.split(",")) if _TICKET_RE.fullmatch(t)
        )


def parse_rows(lines: Iterable[str]) -> tuple[_Row, ...]:
    """The ledger rows among ``lines`` in time order (a line that is no row is skipped; the first cell of a name wins)."""
    rows: list[_Row] = []
    for line in lines:
        match = _ROW_RE.match(line.strip())
        if not match:
            continue
        cells: dict[str, str] = {}
        text = ""
        for cell in (c.strip() for c in match.group(3).split(" | ")):
            named = _CELL_RE.match(cell)
            if named:
                cells.setdefault(named.group(1), named.group(2).strip())
            else:
                text = cell
        rows.append(
            _Row(
                at=datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(
                    tzinfo=UTC
                ),
                kind=match.group(2),
                cells=cells,
                text=text,
            )
        )
    return tuple(sorted(rows, key=lambda r: r.at))


def short_history_days(
    rows: Sequence[_Row], since: datetime, now: datetime, floor: int
) -> tuple[date, ...]:
    """The whole UTC days after ``since``'s and before ``now``'s that hold fewer than ``floor`` rows.

    The ledger takes thousands of rows a day, so such a day was not read: a ticket first claimed on it would be read as
    first claimed later, and counted in the wrong group (OMN-28005).
    """
    held = Counter(row.at.astimezone(UTC).date() for row in rows)
    first = since.astimezone(UTC).date() + timedelta(days=1)
    whole = (now.astimezone(UTC).date() - first).days
    days = (first + timedelta(days=offset) for offset in range(whole))
    return tuple(day for day in days if held[day] < floor)


class _Ticket(BaseModel):
    """Everything the rows say about one ticket."""

    claims: list[tuple[datetime, str, str]] = []  # (at, lane, arm cell or "")
    claim_scripts: list[
        tuple[datetime, bool]
    ] = []  # (at, actor is a script or arm=none): not a regression signal
    lane_hours: float = 0.0
    open_lanes: int = 0
    rsd_checks: list[
        str
    ] = []  # the rsd-check= cells of the ticket's TERMINALs: what an rsd lane says its /rsd check returned
    rsd_marked: bool = False  # any row of the ticket carries an RSD cell
    open_spans: list[
        tuple[datetime, datetime]
    ] = []  # CLAIMs no TERMINAL closed: (claim, the lane's last row)
    none_unjustified: list[
        bool
    ] = []  # per arm=none CLAIM: its work-kind is not supported by the CLAIM's own cells
    accepted: list[datetime] = []
    refused: list[datetime] = []
    blocked: list[ModelBlockedOutcome] = []


def _hours(delta: timedelta) -> float:
    return delta.total_seconds() / 3600.0


def _number(ticket: str) -> int:
    return int(ticket.removeprefix("OMN-"))


class HandlerRsdArmOutcomes:
    """The per-arm report: hand-offs, lane-hours, merges, reds, spend, reopens, blocked outcomes and the primary outcome."""

    def handle(self, request: ModelRsdArmOutcomesRequest) -> ModelRsdArmOutcomesResult:
        cfg = request.config
        tickets = self._tickets(request, cfg)
        standing = {t for t in tickets if t in cfg.standing_tickets}
        # the rollout's own build work (the ticket of this comparison and its children) is in neither arm: its lanes were briefed by hand, before the assignment ran
        rollout = {t for t in tickets if t in cfg.rollout_tickets} - standing
        groups, violations, history_excluded, notes = self._groups(
            tickets, standing | rollout, cfg, request.rows.covers_from
        )
        prs = self._pr_index(request)
        arm_of = {name: arm for arm, names in groups.items() for name in names}
        reports = tuple(
            self._report(arm, groups.get(arm, []), tickets, prs, arm_of, request, cfg)
            for arm in _ARMS_IN_ORDER
        )
        by_arm = {r.arm: r for r in reports}
        comparison = self._comparison(
            by_arm[EnumRsdArm.RSD],
            by_arm[EnumRsdArm.CONTROL],
            notes,
            request,
            cfg,
        )
        covered = max(
            0.0,
            _hours(
                cfg.adoption_at
                - max(
                    request.rows.covers_from + timedelta(days=cfg.history_margin_days),
                    cfg.adoption_at - timedelta(days=cfg.baseline_days),
                )
            )
            / 24,
        )
        header = (
            f"rsd_arm_outcomes now {_stamp(request.now)} | rows read {_stamp(request.rows.read_at)} basis {request.rows.basis} "
            f"| baseline covers {covered:.1f} of {cfg.baseline_days} days before {_stamp(cfg.adoption_at)} | install recorded {_stamp(cfg.installed_at)}, tickets first claimed between the adoption and it {notes['before_install']} "
            f"| pull requests read {_stamp(request.pull_requests.read_at if request.pull_requests else None)} "
            f"covering from {_stamp(request.pull_requests.covers_from if request.pull_requests else None)} (a merge before it reads as not merged) "
            f"| intent to treat: tickets whose only lanes are arm=none {notes['none_only']}, rsd-number tickets with no rsd-check cell on a TERMINAL {notes['rsd_undelivered']}, control-number tickets whose rows carry an rsd cell {notes['control_contaminated']}, tickets with no arm cell {notes['unassigned']} "
            f"| standing tickets excluded {len(standing)}, rollout tickets excluded {len(rollout)} | tickets too near the rows' start to tell a first claim {history_excluded} | assignment violations {len(violations)}"
        )
        return ModelRsdArmOutcomesResult(
            now=request.now,
            baseline_covered_days=round(covered, 3),
            assignment_violations=tuple(violations[:_LISTED_VIOLATIONS]),
            standing_excluded=len(standing),
            rollout_excluded=len(rollout),
            history_excluded=history_excluded,
            none_only=notes["none_only"],
            unassigned=notes["unassigned"],
            before_install=notes["before_install"],
            rsd_undelivered=notes["rsd_undelivered"],
            control_contaminated=notes["control_contaminated"],
            arms=reports,
            comparison=comparison,
            lines=(header, *(r.line for r in reports), comparison.line),
        )

    # ------------------------------------------------------------------ the rows

    @staticmethod
    def _tickets(
        request: ModelRsdArmOutcomesRequest, cfg: ModelRsdArmOutcomesConfig
    ) -> dict[str, _Ticket]:
        rows = tuple(
            r for r in parse_rows(request.rows.rows) if r.at <= request.now
        )  # a report is as of its now: a later row is not read
        found: dict[str, _Ticket] = defaultdict(_Ticket)
        claim_ticket: dict[tuple[str, str], str] = {}
        closed: set[tuple[str, str]] = set()
        open_claims: dict[str, list[str]] = defaultdict(list)
        last_row: dict[str, datetime] = {}
        stamp = "%Y-%m-%dT%H:%M:%SZ"
        for row in rows:
            tickets = row.tickets()
            lane = row.cells.get("lane", "")
            if lane:
                last_row[lane] = row.at
            if tickets and any(c in row.cells for c in _RSD_CELLS):
                found[tickets[0]].rsd_marked = True
            if row.kind == "CLAIM" and tickets:
                ticket = found[tickets[0]]
                arm = row.cells.get("arm", "")
                ticket.claims.append((row.at, lane, arm))
                if arm == "none":
                    kind = row.cells.get("work-kind", "")
                    supported = kind == "open-ended" or (
                        kind in ("continuation", "review") and bool(row.cells.get("pr"))
                    )
                    ticket.none_unjustified.append(not supported)
                ticket.claim_scripts.append(
                    (
                        row.at,
                        row.cells.get("actor", "").startswith("script:")
                        or arm == "none",
                    )
                )
                claim_ticket[(lane, row.at.strftime(stamp))] = tickets[0]
                open_claims[lane].append(row.at.strftime(stamp))
            elif row.kind == "TERMINAL":
                if tickets and "rsd-check" in row.cells:
                    found[tickets[0]].rsd_checks.append(row.cells["rsd-check"])
                key = (lane, row.cells.get("closes-CLAIM", ""))
                if key not in claim_ticket or key in closed:
                    # no closes-CLAIM cell (one TERMINAL in seven): it ends the lane's newest CLAIM still open
                    key = (
                        lane,
                        next(
                            (
                                c
                                for c in reversed(open_claims[lane])
                                if (lane, c) not in closed
                            ),
                            "",
                        ),
                    )
                owner = claim_ticket.get(key) or (tickets[0] if tickets else None)
                if owner and key in claim_ticket and key not in closed:
                    closed.add(key)
                    started = datetime.strptime(key[1], stamp).replace(tzinfo=UTC)
                    found[owner].lane_hours += max(0.0, _hours(row.at - started))
                if owner and row.cells.get("outcome") == "blocked":
                    missing = row.cells.get("blocker") or row.text
                    found[owner].blocked.append(
                        ModelBlockedOutcome(
                            ticket=owner, lane=lane, missing_item=missing[:160]
                        )
                    )
            if (
                row.kind == "MSG"
                and row.cells.get("to") == cfg.handoff_recipient
                and tickets
            ):
                found[tickets[0]].accepted.append(row.at)
            elif tickets and (
                "refused-needs" in row.cells or _REFUSED_RE.search(row.text)
            ):
                found[tickets[0]].refused.append(row.at)
        for (lane, claimed_at), owner in claim_ticket.items():
            if (lane, claimed_at) not in closed:
                found[owner].open_lanes += 1
                started_at = datetime.strptime(claimed_at, stamp).replace(tzinfo=UTC)
                found[owner].open_spans.append(
                    (started_at, last_row.get(lane, started_at))
                )
        return dict(found)

    @staticmethod
    def _groups(
        tickets: dict[str, _Ticket],
        standing: set[str],
        cfg: ModelRsdArmOutcomesConfig,
        covers_from: datetime,
    ) -> tuple[dict[EnumRsdArm, list[str]], list[str], int, dict[str, int]]:
        groups: dict[EnumRsdArm, list[str]] = defaultdict(list)
        violations: list[str] = []
        notes = {
            "none_only": 0,
            "rsd_undelivered": 0,
            "control_contaminated": 0,
            "unassigned": 0,
            "before_install": 0,
        }
        history_excluded = 0
        floor = cfg.adoption_at - timedelta(days=cfg.baseline_days)
        known_from = covers_from + timedelta(days=cfg.history_margin_days)
        for name in sorted(tickets, key=_number):
            if name in standing or not tickets[name].claims:
                continue
            first = min(c[0] for c in tickets[name].claims)
            if first < known_from:
                history_excluded += 1  # the rows start too near its first visible CLAIM to tell a first claim from a reclaim
                continue
            if first < cfg.adoption_at:
                if first >= floor:
                    groups[EnumRsdArm.BASELINE].append(name)
                continue
            if cfg.installed_at is None or first < cfg.installed_at:
                notes["before_install"] += (
                    1  # the arm-writing brief was not yet running where this ticket was claimed
                )
                continue
            seen = {c[2] for c in tickets[name].claims if c[2]}
            if not seen:
                notes["unassigned"] += 1
                violations.append(
                    f"{name}: claimed after the install with no arm= cell (counted in the arm its number picks)"
                )
            # Intent to treat: a ticket is in the arm its number picks, whatever its lanes declared, so no brief can move a ticket out of an arm.
            picked = "control" if _number(name) % cfg.holdout_modulus == 0 else "rsd"
            wrong = sorted(c for c in seen if c in ("rsd", "control") and c != picked)
            if wrong:
                violations.append(
                    f"{name}: arm={wrong[0]} but the ticket number picks arm={picked}"
                )
            if seen == {"none"}:
                notes["none_only"] += 1
                if any(tickets[name].none_unjustified):
                    violations.append(
                        f"{name}: arm=none whose work-kind its CLAIM does not support (continuation and review name a pr=, open-ended names itself)"
                    )
            if picked == "rsd" and not tickets[name].rsd_checks:
                notes["rsd_undelivered"] += 1
            if picked == "control" and tickets[name].rsd_marked:
                notes["control_contaminated"] += 1
                violations.append(
                    f"{name}: a control-number ticket whose rows carry an rsd-check or rsd-build cell"
                )
            groups[EnumRsdArm(picked)].append(name)
        return groups, violations, history_excluded, notes

    @staticmethod
    def _pr_index(request: ModelRsdArmOutcomesRequest) -> dict[str, list[ModelPrFact]]:
        index: dict[str, list[ModelPrFact]] = defaultdict(list)
        for pr in request.pull_requests.pull_requests if request.pull_requests else ():
            if pr.merged_at is not None and pr.merged_at > request.now:
                pr = pr.model_copy(
                    update={"merged_at": None}
                )  # merged after the report's now: not merged yet
            for ticket in pr.tickets:
                index[ticket].append(pr)
        return index

    # ------------------------------------------------------------------ one group

    def _report(
        self,
        arm: EnumRsdArm,
        names: Sequence[str],
        tickets: dict[str, _Ticket],
        prs: dict[str, list[ModelPrFact]],
        arm_of: dict[str, EnumRsdArm],
        request: ModelRsdArmOutcomesRequest,
        cfg: ModelRsdArmOutcomesConfig,
    ) -> ModelArmReport:
        window = timedelta(days=cfg.reopen_window_days)
        pr_read = request.pull_requests is not None
        reopen = (
            {
                f.ticket: f.reopened_at
                if f.reopened_at is not None and f.reopened_at <= request.now
                else None
                for f in request.reopens.tickets
            }
            if request.reopens
            else None
        )
        maturity = timedelta(days=cfg.maturity_days)
        accepted = refused = none = merged = mature = 0
        reds: int | None = 0 if pr_read else None
        hours_to_merge: list[float] = []
        lane_hours = lane_hours_mature = 0.0
        claims_mature = open_mature = 0
        open_lanes = reclaimed = reopened = clean = pending = unknown = 0
        blocked: list[ModelBlockedOutcome] = []
        for name in names:
            row = tickets[name]
            mine = prs.get(name, [])
            merges = [p.merged_at for p in mine if p.merged_at]
            # merged: some pull request naming the ticket merged and none is still open; the window and the time to merge start at the first merge,
            # so a corrective pull request later never resets them
            merged_at = (
                min(merges) if merges and all(p.merged_at for p in mine) else None
            )
            # an unclosed CLAIM counts its hours to the last row its lane wrote (the evidence that it worked), never past the report's now: a dead lane
            # that wrote nothing costs nothing, a corrective lane after the merge costs what it wrote, and no figure depends on when the report is run
            hours = row.lane_hours + sum(
                max(0.0, _hours(end - start)) for start, end in row.open_spans
            )
            lane_hours += hours
            first_claim = min(c[0] for c in row.claims)
            ripe = (
                first_claim + maturity <= request.now and first_claim < cfg.intake_end
            )
            mature += ripe
            lane_hours_mature += hours if ripe else 0.0
            claims_mature += len(row.claims) if ripe else 0
            open_mature += row.open_lanes if ripe else 0
            open_lanes += row.open_lanes
            blocked += row.blocked
            first_ok = min(row.accepted) if row.accepted else None
            first_bad = min(row.refused) if row.refused else None
            if first_ok is None and first_bad is None:
                none += 1
            elif first_bad is not None and (first_ok is None or first_bad < first_ok):
                refused += 1
            else:
                accepted += 1
            if reds is not None:
                known = [p.reds_after_handoff for p in mine]
                reds = (
                    None
                    if any(v is None for v in known)
                    else reds + sum(v for v in known if v is not None)
                )
            if merged_at is None:
                continue
            merged += 1
            first_claim = min(c[0] for c in row.claims)
            hours_to_merge.append(max(0.0, _hours(merged_at - first_claim)))
            settled = (
                max(merges) + window
            )  # no change for a whole window after the last merge: a companion merged late never hands in a short window
            reclaimed += sum(
                1
                for (at, skip) in row.claim_scripts
                if merged_at < at <= settled and not skip
            )
            greens = [p.required_green_at_merge for p in mine]
            reopened_at = reopen.get(name) if reopen is not None else None
            if (
                reopen is not None
                and name in reopen
                and reopened_at is not None
                and merged_at < reopened_at <= settled
            ):
                reopened += 1
            if not ripe:
                continue  # the primary outcome judges tickets old enough to have merged and run their reopen window
            if any(g is False for g in greens) or (
                reopened_at is not None and merged_at < reopened_at <= settled
            ):
                continue
            shared = any(
                arm_of.get(other, arm) is not arm for p in mine for other in p.tickets
            )  # one pull request naming tickets of both arms credits the same work to both
            spread = (
                max(merges) - merged_at > window
            )  # merges more than a window apart: the first one's window says nothing of the work finished last
            if (
                any(g is None for g in greens)
                or reopen is None
                or name not in reopen
                or shared
                or spread
            ):
                unknown += 1
                mature -= 1  # an unknown ticket leaves the cohort, with its hours, in both arms alike; the share of them is gated
                lane_hours_mature -= hours
                claims_mature -= len(row.claims)
                open_mature -= row.open_lanes
            elif settled > request.now:
                pending += 1
            else:
                clean += 1
        n = len(names)
        fractions = (
            clean / mature if mature else None,
            clean / lane_hours_mature if lane_hours_mature > 0 else None,
        )
        receipts = self._spend(names, request)
        report = ModelArmReport(
            arm=arm,
            n_tickets=n,
            n_mature=mature,
            claims_mature=claims_mature,
            open_lanes_mature=open_mature,
            lane_hours_mature=round(lane_hours_mature, 2),
            handoff_first_accepted=accepted,
            handoff_first_refused=refused,
            no_handoff=none,
            merged=merged if pr_read else None,
            not_merged=n - merged if pr_read else None,
            reds_after_handoff=reds,
            median_claim_to_merge_hours=round(statistics.median(hours_to_merge), 2)
            if hours_to_merge and pr_read
            else None,
            lane_hours=round(lane_hours, 2),
            open_lanes=open_lanes,
            tokens_in=receipts[0],
            tokens_out=receipts[1],
            cost_usd=receipts[2],
            reopened_within_window=reopened if reopen is not None else None,
            reclaimed_within_window=reclaimed,
            blocked_count=len(blocked),
            blocked=tuple(blocked[: cfg.blocked_listed]),
            clean=clean,
            clean_pending_window=pending,
            clean_unknown=unknown,
            clean_fraction=None if fractions[0] is None else round(fractions[0], 4),
            clean_per_lane_hour=None
            if fractions[1] is None
            else round(fractions[1], 4),
            line="",
        )
        return report.model_copy(update={"line": self._line(report, request, cfg)})

    @staticmethod
    def _spend(
        names: Sequence[str], request: ModelRsdArmOutcomesRequest
    ) -> tuple[int | None, int | None, float | None]:
        if request.receipts is None:
            return None, None, None
        wanted = set(names)
        mine = [r for r in request.receipts.receipts if r.ticket in wanted]
        tokens_in = (
            None
            if any(r.tokens_in is None for r in mine)
            else sum(r.tokens_in or 0 for r in mine)
        )
        tokens_out = (
            None
            if any(r.tokens_out is None for r in mine)
            else sum(r.tokens_out or 0 for r in mine)
        )
        cost = (
            None
            if any(r.cost_usd is None for r in mine)
            else round(sum(r.cost_usd or 0.0 for r in mine), 4)
        )
        return tokens_in, tokens_out, cost

    @staticmethod
    def _line(
        r: ModelArmReport,
        request: ModelRsdArmOutcomesRequest,
        cfg: ModelRsdArmOutcomesConfig,
    ) -> str:
        def show(value: object) -> str:
            return _UNREAD if value is None else str(value)

        days = cfg.reopen_window_days
        return (
            f"arm={r.arm.value} n={r.n_tickets} | first hand-off accepted={r.handoff_first_accepted} refused={r.handoff_first_refused} "
            f"none={r.no_handoff} | merged={show(r.merged)}/{r.n_tickets} reds_after_handoff={show(r.reds_after_handoff)} "
            f"median_claim_to_merge_h={show(r.median_claim_to_merge_hours)} | lane_hours={r.lane_hours} open_lanes={r.open_lanes} "
            f"| tokens_in={show(r.tokens_in)} tokens_out={show(r.tokens_out)} cost_usd={show(r.cost_usd)} "
            f"| reopened_{days}d={show(r.reopened_within_window)} reclaimed_{days}d={r.reclaimed_within_window} "
            f"| blocked={r.blocked_count} | mature(>={cfg.maturity_days}d)={r.n_mature}/{r.n_tickets} lane_hours_mature={r.lane_hours_mature} "
            f"clean={r.clean}/{r.n_mature} pending_window={r.clean_pending_window} unknown={r.clean_unknown} "
            f"clean_fraction={show(r.clean_fraction)} clean_per_lane_hour={show(r.clean_per_lane_hour)} "
            f"| read pr {_stamp(request.pull_requests.read_at if request.pull_requests else None)} "
            f"receipts {_stamp(request.receipts.read_at if request.receipts else None)} "
            f"reopens {_stamp(request.reopens.read_at if request.reopens else None)}"
        )

    # ------------------------------------------------------------------ the comparison

    @staticmethod
    def _comparison(
        rsd: ModelArmReport,
        control: ModelArmReport,
        notes: dict[str, int],
        request: ModelRsdArmOutcomesRequest,
        cfg: ModelRsdArmOutcomesConfig,
    ) -> ModelComparison:
        after = rsd.n_tickets + control.n_tickets
        unassigned_share = notes["unassigned"] / after if after else 0.0
        contaminated = (
            notes["control_contaminated"] / control.n_tickets
            if control.n_tickets
            else 0.0
        )
        undelivered = notes["rsd_undelivered"] / rsd.n_tickets if rsd.n_tickets else 0.0
        # each gate reads the worse arm: a pooled share could let one arm lose most of its tickets or lanes unnoticed
        unknown_share = max(
            r.clean_unknown / (r.n_mature + r.clean_unknown)
            if r.n_mature + r.clean_unknown
            else 0.0
            for r in (rsd, control)
        )
        open_share = max(
            r.open_lanes_mature / r.claims_mature if r.claims_mature else 0.0
            for r in (rsd, control)
        )
        if request.pull_requests is None or request.reopens is None:
            state = EnumComparisonState.UNREAD
        elif cfg.installed_at is None:
            state = EnumComparisonState.NOT_INSTALLED
        elif request.now < cfg.reading_at:
            state = EnumComparisonState.BEFORE_READING
        elif (
            request.rows.covers_from + timedelta(days=cfg.history_margin_days)
            > cfg.installed_at
        ):
            state = (
                EnumComparisonState.ROWS_TOO_SHORT
            )  # tickets claimed just after the install could not be told from reclaims
        elif contaminated > cfg.max_control_contaminated_share:
            state = EnumComparisonState.CONTROL_CONTAMINATED
        elif undelivered > cfg.max_rsd_undelivered_share:
            state = EnumComparisonState.TREATMENT_UNDELIVERED
        elif any(
            abs((s.read_at - request.now).total_seconds())
            > cfg.source_skew_hours * 3600
            for s in (request.pull_requests, request.reopens)
        ):
            state = (
                EnumComparisonState.SOURCE_NOT_AS_OF
            )  # a pull request's open or closed state is known only as of its read
        elif unknown_share > cfg.max_unknown_share:
            state = EnumComparisonState.UNKNOWN_FACTS
        elif open_share > cfg.max_open_lane_share:
            state = EnumComparisonState.OPEN_LANES
        elif min(rsd.lane_hours_mature, control.lane_hours_mature) <= 0:
            state = EnumComparisonState.NO_LANE_HOURS
        elif unassigned_share > cfg.max_unassigned_share:
            state = EnumComparisonState.UNASSIGNED_SHARE
        elif min(rsd.n_mature, control.n_mature) < cfg.min_tickets_per_arm:
            state = EnumComparisonState.INSUFFICIENT_N
        else:
            state = EnumComparisonState.REPORTABLE
        difference = (
            None
            if rsd.clean_per_lane_hour is None or control.clean_per_lane_hour is None
            else round(rsd.clean_per_lane_hour - control.clean_per_lane_hour, 4)
        )
        shown = _UNREAD if difference is None else str(difference)
        no_verdict = state is not EnumComparisonState.REPORTABLE
        line = (
            f"primary outcome ({PRIMARY_OUTCOME}) | state={state.value} (minimum {cfg.min_tickets_per_arm} mature tickets per arm, "
            f"unknown facts {rsd.clean_unknown + control.clean_unknown} ({unknown_share:.2f} of {cfg.max_unknown_share:.2f} allowed), open lanes {open_share:.2f} of {cfg.max_open_lane_share:.2f}, unassigned share {unassigned_share:.2f} of {cfg.max_unassigned_share:.2f} allowed, control contamination {contaminated:.2f} of {cfg.max_control_contaminated_share:.2f}, rsd undelivered {undelivered:.2f} of {cfg.max_rsd_undelivered_share:.2f}, reading at {_stamp(cfg.reading_at)}, a ticket still inside its reopen window at the reading counts as not clean ({rsd.clean_pending_window + control.clean_pending_window}); "
            f"{'no verdict stated' if no_verdict else 'counts only, no causal claim'}) "
            f"| rsd assigned={rsd.n_tickets} mature n={rsd.n_mature} clean={rsd.clean} lane_hours_mature={rsd.lane_hours_mature} "
            f"| control assigned={control.n_tickets} mature n={control.n_mature} clean={control.clean} "
            f"lane_hours_mature={control.lane_hours_mature} | difference_per_lane_hour={shown}"
        )
        return ModelComparison(
            state=state,
            primary_outcome=PRIMARY_OUTCOME,
            min_tickets_per_arm=cfg.min_tickets_per_arm,
            rsd_n=rsd.n_mature,
            control_n=control.n_mature,
            rsd_clean=rsd.clean,
            control_clean=control.clean,
            rsd_lane_hours=rsd.lane_hours_mature,
            control_lane_hours=control.lane_hours_mature,
            difference_per_lane_hour=difference,
            line=line,
        )
