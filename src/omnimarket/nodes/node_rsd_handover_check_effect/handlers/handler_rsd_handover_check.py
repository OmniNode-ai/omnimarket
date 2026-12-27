# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the repository's own checks at the pushed commit, before the hand-over (OMN-28204).

What runs is the part of CI that one job can carry, the checks that returned most changes first: the
contract's static checks, the hooks and commands only CI runs, the evidence the change adds, and the
tests of the CI selection that read every change or name a changed file. CI runs the rest, and the
notes say how much that is. A red that the base shows too is not this change's.

Anything that cannot run, is refused or passes the time limit is CANNOT-CHECK, never READY; it says
nothing about the change and stops no hand-over.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from uuid import uuid4

import yaml

from omnimarket.handlers.ledger_row_parser import (
    LedgerRowRefusalError,
    parse_ledger_row,
)
from omnimarket.handlers.work_ledger_query_topics import work_ledger_query_topics
from omnimarket.handlers.work_ledger_text import ledger_order_key
from omnimarket.models.scm import ModelScmTopics
from omnimarket.models.work_ledger_query.model_work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
    ModelWorkLedgerRowRecord,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.adapters.readers import (
    git_show,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import contract_delivers
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    requirements_by_label,
)
from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
    BusTicketReader,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DispatchBudget,
    clamp_to_budget,
    dispatch_budget,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.early_rules import (
    judge_sets,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_rules import (
    normalise,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    BoundedCommands,
    CannotCheckError,
    NotReadyError,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.change_parts import (
    ChangeParts,
    Red,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.criteria_at_head import (
    check_criteria_at_head,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.repository_tests import (
    plan_tests,
)

Part = tuple[str, Callable[[], list[Red]]]


class _UnreadListError(Exception):
    """The list the job was given could not be read, so nothing is judged."""


class HandlerRsdHandoverCheck:
    """Refuse an unpushed or dirty tree, then run the change's checks side by side."""

    def handle(
        self, request: ModelRsdHandoverCheckRequest
    ) -> ModelRsdHandoverCheckResult:
        started = time.monotonic()
        notes: list[str] = []
        verdict, item, why, tail = EnumHandoverVerdict.READY, "", "", ""
        try:
            with dispatch_budget(request.time_limit_s) as budget:
                self._check(request, budget, notes)
        except NotReadyError as exc:
            verdict, item, tail = EnumHandoverVerdict.NOT_READY, exc.item, exc.tail
        except CannotCheckError as exc:
            verdict, why = EnumHandoverVerdict.CANNOT_CHECK, str(exc)
        except Exception as exc:  # a checker that raised reached no verdict
            verdict = EnumHandoverVerdict.CANNOT_CHECK
            why = f"a checker raised {type(exc).__name__}: {exc}"
        return ModelRsdHandoverCheckResult(
            correlation_id=request.correlation_id,
            verdict=verdict,
            item=item,
            why=" ".join(why.split()),
            tail=tail,
            notes=tuple(notes),
            seconds=round(time.monotonic() - started),
        )

    def _check(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
    ) -> None:
        root = Path(request.worktree).resolve()
        if not root.is_dir():
            raise CannotCheckError(f"worktree is not a directory: {request.worktree}")
        runner = BoundedCommands(root, budget, request.output_tail_lines)
        if runner.git("status", "--porcelain", "--untracked-files=normal"):
            raise CannotCheckError("worktree is not clean; commit and push first")
        contract = f"contracts/{request.ticket}.yaml"
        if not runner.git("branch", "-r", "--contains", "HEAD"):
            # Criteria drift needs no push, so it is named before one is asked for.
            if (root / contract).is_file():
                base = runner.git("merge-base", request.base, "HEAD")
                # An unread ticket is not the answer here: the push is asked for first.
                with contextlib.suppress(CannotCheckError):
                    self._criteria_drift(request, root, contract, base)
            raise CannotCheckError("HEAD is on no remote branch; push it first")
        base = runner.git("merge-base", request.base, "HEAD")
        if not (root / contract).is_file():
            raise CannotCheckError(f"missing contract {contract}")
        # The static checks run first and alone: they take seconds and name a contract fault
        # whatever the time limit leaves for the rest. The delivers comparison is the first of
        # them, so a contract the change left alone is compared too.
        self._delivers_as_given(request, root / contract, contract, notes)
        self._static_contract_checks(request.ticket, runner, contract, base)
        # An unread ticket is answered last: it hides no red of the other parts. The ticket
        # text is live, so this is read on every run and never taken over from an earlier one.
        unread: CannotCheckError | None = None
        try:
            self._criteria_drift(request, root, contract, base)
        except CannotCheckError as exc:
            unread = exc
            notes.append(f"criteria drift: did not finish: {exc}")
        if (root / "uv.lock").is_file():
            code, output = runner.run(
                ["uv", "sync", "-q", "--frozen"], "environment sync"
            )
            if code != 0:
                raise CannotCheckError(
                    f"the environment sync exited {code}: {runner.tail(output)}"
                )
        with tempfile.TemporaryDirectory(prefix="rsd-handover-") as scratch:
            parts = ChangeParts(
                runner, base, request.checks, Path(scratch).resolve(), notes
            )
            settings = request.model_dump_json(
                exclude={"correlation_id", "time_limit_s", "workers"}
            )
            passed = _PassedParts(runner, base, settings)
            try:
                parts.prepare()
                self._run_parts(
                    self._parts(request, runner, parts, base, contract, notes),
                    request.workers,
                    passed,
                    notes,
                )
            finally:
                parts.close()
        if unread is not None:
            raise unread

    def _parts(
        self,
        request: ModelRsdHandoverCheckRequest,
        runner: BoundedCommands,
        parts: ChangeParts,
        base: str,
        contract: str,
        notes: list[str],
    ) -> list[Part]:
        changed = runner.git(
            "diff", "--name-only", "--no-renames", base, "HEAD"
        ).splitlines()
        checks = request.checks
        plan = plan_tests(
            runner,
            changed,
            checks.tests,
            direct_seconds=(
                request.direct_test_seconds
                if checks.direct_test_seconds is None
                else checks.direct_test_seconds
            ),
            heavy_seconds=request.heavy_test_seconds,
        )
        if plan.left:
            notes.append(f"test files left to CI: {len(plan.left)}")
        found: list[Part] = [
            (name, partial(parts.command, name, argv))
            for name, argv in checks.commands.items()
        ]
        # The tests every change runs hold the slowest files, so they take two processes.
        groups = {
            "tests of every change, 1": plan.every[::2],
            "tests of every change, 2": plan.every[1::2],
            "changed tests": plan.changed,
            "tests naming a changed file": plan.direct,
        }
        found += [
            (f"{name} ({len(files)})", partial(parts.tests, files))
            for name, files in groups.items()
            if files
        ]
        found += [(f"hook {h}", partial(parts.hook, h)) for h in checks.hooks]
        found += [
            (f"evidence {item} {value}", partial(parts.evidence, item, value))
            for item, value in parts.evidence_tests(contract)
        ]
        return found

    @staticmethod
    def _run_parts(
        parts: list[Part], workers: int, passed: _PassedParts, notes: list[str]
    ) -> None:
        """Run every part, then answer once: a red before a part that could not run."""
        reds: list[Red] = []
        refused: list[CannotCheckError] = []
        todo = [part for part in parts if not passed.holds(part[0])]
        if len(todo) < len(parts):
            notes.append(f"passed before on this tree: {len(parts) - len(todo)} parts")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for (name, _), future in [(p, pool.submit(_timed, p)) for p in todo]:
                try:
                    found, seconds = future.result()
                except CannotCheckError as exc:
                    refused.append(exc)
                    notes.append(f"{name}: did not finish: {exc}")
                    continue
                reds += found
                notes.append(f"{name}: {len(found)} red in {seconds:.0f}s")
                if not found:
                    passed.add(name)
        passed.write()
        if reds:
            notes += [f"red: {red.item}" for red in reds]
            raise NotReadyError(*reds[0])
        if refused:
            raise refused[0]

    def _criteria_drift(
        self, request: ModelRsdHandoverCheckRequest, root: Path, rel: str, base: str
    ) -> None:
        # ``base`` is the merge base, so the contract there is the one the change started from.
        try:
            check_criteria_at_head(
                request.ticket,
                (root / rel).read_text(encoding="utf-8"),
                git_show(root, base, rel),
                rel,
                BusTicketReader(
                    bus_lane=request.ticket_bus_lane,
                    timeout_seconds=request.ticket_read_timeout_s,
                ),
            )
        except yaml.YAMLError as exc:
            raise CannotCheckError(f"{rel} is not valid YAML: {exc}") from exc

    def _delivers_as_given(
        self,
        request: ModelRsdHandoverCheckRequest,
        path: Path,
        rel: str,
        notes: list[str],
    ) -> None:
        """NOT-READY when the contract delivers less than the job was given.

        A label delivered beyond the given list is named in a note and never stops: the
        contract lists what every job of the change delivers. Whatever cannot be read is a
        note and no judgment.
        """
        try:
            given, rows = _given_list(request, notes)
            delivered = _delivered_labels(request, path)
            lane = request.job_record.lane if request.job_record else ""
            extra = tuple(label for label in delivered if label not in given)
            if extra:
                peers = _peer_holders(rows, extra, lane, request.ticket)
                notes.append(
                    f"also delivers {', '.join(extra)}, not given to this job"
                    + (f"; {', '.join(peers)}" if peers else "")
                )
        except _UnreadListError as exc:
            notes.append(str(exc))
            return
        except Exception as exc:  # a reader that raised read nothing
            notes.append(
                f"authorised list not read: the comparison raised {type(exc).__name__}"
            )
            return
        # The delivered side is cut to the given labels, so no extra one reaches the rule; and
        # no appended label or stated reason excuses a missing one.
        kept = tuple(label for label in delivered if label in given)
        if all(
            found.verdict.value != "contradiction"
            for found in judge_sets(given, kept, (), None)
        ):
            return
        missing = ",".join(label for label in given if label not in delivered)
        raise NotReadyError(
            f"{rel}:delivers-differs:missing={missing}",
            f"The job was given {','.join(given)} and {rel} delivers "
            f"{','.join(delivered)}. Deliver every given label, or ask the parent lane "
            "to approve another list.",
        )

    def _static_contract_checks(
        self, ticket: str, runner: BoundedCommands, rel: str, base: str
    ) -> None:
        root = runner.root
        text = (root / rel).read_text(encoding="utf-8")
        refusal = contract_prerequisite(
            ticket, text, base_text=git_show(root, base, rel)
        )
        if refusal is not None:
            if "INVALID_CHECK_VALUE_NOT_A_COMMAND" in refusal:
                raise CannotCheckError(f"refused command: {refusal}")
            unbound = re.search(r"unbound acceptance criteria: (.+)$", refusal)
            item = f"{rel}:unbound:{unbound[1].replace(' ', '')}" if unbound else rel
            raise NotReadyError(item, refusal)
        # The evidence-binds check, by the command CI and pre-commit run.
        code, output = runner.run(
            [
                sys.executable,
                "-m",
                "omnimarket.nodes.node_dod_evidence_binds_check_compute",
                "--root",
                str(root),
                "--base-ref",
                base,
                rel,
            ],
            "evidence-binds check",
        )
        if code == 0:
            return
        if "::error" in output:
            raise NotReadyError(f"{rel}:evidence-binds", runner.tail(output))
        raise CannotCheckError(
            f"the evidence-binds check exited {code}: {runner.tail(output)}"
        )


def read_job_rows(
    request: ModelWorkLedgerQueryRequest, *, bus_lane: str, timeout_s: float
) -> tuple[ModelWorkLedgerQueryResult, str]:
    """One work ledger query over the bus, and the broker login this host asked with."""
    # Imported here: a test with this function replaced must not need a bus client.
    from omnimarket.delegated_test_loop.lane_bus import (
        LabRunBusError,
        bound_lane_principal,
    )
    from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import BusQueryCaller

    logins: list[str] = []

    def topics() -> ModelScmTopics:
        # The caller asks for the topics inside its open bus, where the login is bound.
        with contextlib.suppress(LabRunBusError):
            logins.append(bound_lane_principal())
        return work_ledger_query_topics()

    terminal = BusQueryCaller(bus_lane, timeout_s, topics=topics).ask(
        request, request.correlation_id
    )
    body = terminal.payload
    inner = body.get("result")
    if "query" not in body and isinstance(inner, dict):
        body = inner
    if terminal.failed:
        raise LabRunBusError("the query node refused the read")
    return ModelWorkLedgerQueryResult.model_validate(body), next(iter(logins), "")


def _cell(row: str, key: str) -> str | None:
    """The value of one cell of a row, by the shared row parser."""
    return next(
        (c.value for c in parse_ledger_row(row).cells if c.key == key),
        None,
    )


def _is_claim_of(row: str, lane: str, ticket: str) -> bool:
    if f"lane={lane}" not in row or " | CLAIM | " not in row:
        return False
    try:
        parsed = parse_ledger_row(row)
    except (LedgerRowRefusalError, ValueError):
        return False
    return parsed.row_lane == lane and ticket in parsed.tickets


def _order_key(row: ModelWorkLedgerRowRecord) -> tuple[int, int]:
    return ledger_order_key(row.ledger_seq, row.legacy_ordinal)


def _own_claim(
    claims: list[ModelWorkLedgerRowRecord],
) -> ModelWorkLedgerRowRecord:
    """The newest stored CLAIM of the job's lane on the ticket: this run's own."""
    if not claims:
        raise _UnreadListError(
            "authorised list not read: no stored CLAIM of this lane on the ticket"
        )
    if all(c.ledger_seq is not None or c.legacy_ordinal is not None for c in claims):
        return max(claims, key=_order_key)
    newest = max(c.row_ts for c in claims)
    last = [c for c in claims if c.row_ts == newest]
    if len(last) != 1:
        raise _UnreadListError(
            "authorised list not read: the stored CLAIM is ambiguous"
        )
    return last[0]


def _labels_of(cell: str) -> tuple[str, ...]:
    """The labels of a comma list in one spelling, by the existing label rule."""
    words = (word.strip() for word in cell.split(","))
    return tuple(dict.fromkeys(normalise(w).upper() for w in words if w))


def _peer_holders(
    rows: tuple[ModelWorkLedgerRowRecord, ...],
    extra: tuple[str, ...],
    lane: str,
    ticket: str,
) -> tuple[str, ...]:
    """Which other job's CLAIM in the same answer holds each extra label, where one does."""
    holders: dict[str, str] = {}
    for row in rows:
        if " | CLAIM | " not in row.raw_row:
            continue
        try:
            parsed = parse_ledger_row(row.raw_row)
            peer = parsed.row_lane
            if peer == lane or ticket not in parsed.tickets:
                continue
            held = _labels_of(_cell(row.raw_row, "delivers") or "")
        except (LedgerRowRefusalError, ValueError):
            continue  # an unread peer row only leaves the job's name out
        for label in held:
            holders.setdefault(label, peer or "")
    return tuple(
        f"{label} is on the CLAIM of {holders[label]}"
        for label in extra
        if holders.get(label)
    )


def _given_list(
    request: ModelRsdHandoverCheckRequest, notes: list[str]
) -> tuple[tuple[str, ...], tuple[ModelWorkLedgerRowRecord, ...]]:
    """The list the job was given (the stored CLAIM's, or the parent's last approval of it),
    with the rows of the one answer it was read from.

    A cut-off answer that holds the job's CLAIM still gives the list.
    """
    record = request.job_record
    if record is None or not record.lane:
        raise _UnreadListError("authorised list not read: no lane name")
    lane, ticket = record.lane, request.ticket
    query = ModelWorkLedgerQueryRequest(
        correlation_id=uuid4(),
        query=EnumWorkLedgerQueryKind.ROWS,
        ticket=ticket,
        kinds=("CLAIM", "MSG"),
    )
    try:
        result, login = read_job_rows(
            query,
            bus_lane=request.ticket_bus_lane,
            timeout_s=clamp_to_budget(request.ticket_read_timeout_s),
        )
        if result.error or result.status != "ok":
            raise ValueError("the answer was refused")
    except Exception as exc:
        raise _UnreadListError(
            f"authorised list not read: approvals not read ({type(exc).__name__})"
        ) from exc
    claim = _own_claim(
        [row for row in result.rows if _is_claim_of(row.raw_row, lane, ticket)]
    )
    cell = _cell(claim.raw_row, "delivers")
    if cell is None or not _labels_of(cell):
        raise _UnreadListError(
            "authorised list not read: the stored CLAIM has no delivers cell"
        )
    approval = _last_approval(claim, result.rows, lane, ticket)
    if approval is None:
        return _labels_of(cell), result.rows
    writer = _cell(approval.raw_row, "principal")
    on_claim_host = not record.host or record.host == _cell(claim.raw_row, "host")
    if not writer or not login or writer == login or not on_claim_host:
        raise _UnreadListError(
            "authorised list not read: approval not verifiable, its writer cannot be "
            "told apart from the job's host"
        )
    notes.append("delivers list taken from the parent lane's last approval")
    return _labels_of(_cell(approval.raw_row, "delivers") or ""), result.rows


def _is_approval(row: str, parent: str, lane: str, ticket: str) -> bool:
    if " | MSG | " not in row or "delivers=" not in row:
        return False
    try:
        parsed = parse_ledger_row(row)
    except (LedgerRowRefusalError, ValueError):
        return False
    to = (_cell(row, "to") or "").split(",")
    return (
        bool(_labels_of(_cell(row, "delivers") or ""))
        and _cell(row, "from") == parent
        and lane in (name.strip() for name in to)
        and ticket in parsed.tickets
    )


def _last_approval(
    claim: ModelWorkLedgerRowRecord,
    rows: tuple[ModelWorkLedgerRowRecord, ...],
    lane: str,
    ticket: str,
) -> ModelWorkLedgerRowRecord | None:
    """The parent's last approval after the CLAIM, in ledger order where the answer carries it."""
    parent = _cell(claim.raw_row, "parent")
    if not parent:
        return None
    found = [r for r in rows if _is_approval(r.raw_row, parent, lane, ticket)]
    if all(
        r.ledger_seq is not None or r.legacy_ordinal is not None
        for r in (claim, *found)
    ):
        after = sorted(
            (r for r in found if _order_key(r) > _order_key(claim)), key=_order_key
        )
    else:
        after = sorted(
            (r for r in found if r.row_ts >= claim.row_ts), key=lambda r: r.row_ts
        )
        seconds = [r.row_ts for r in (claim, *after)]
        if len(set(seconds)) != len(seconds):
            raise _UnreadListError(
                "authorised list not read: approvals not read, order indeterminate "
                "within one second"
            )
    return after[-1] if after else None


def _delivered_labels(
    request: ModelRsdHandoverCheckRequest, path: Path
) -> tuple[str, ...]:
    """What the contract at HEAD delivers: its list, else every criterion of the live ticket."""
    document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    listed = contract_delivers(document)
    if listed:
        return _labels_of(",".join(listed))
    read = BusTicketReader(
        bus_lane=request.ticket_bus_lane,
        timeout_seconds=request.ticket_read_timeout_s,
    ).read(request.ticket)
    labels = tuple(requirements_by_label(read.description or ""))
    if not labels:
        raise _UnreadListError(
            "ticket labels not read: "
            f"{read.unavailable_reason or 'the ticket lists no labelled criterion'}"
        )
    return labels


def _timed(part: Part) -> tuple[list[Red], float]:
    started = time.monotonic()
    return part[1](), time.monotonic() - started


class _PassedParts:
    """The parts that passed on this very tree, base and settings, kept beside the git data.

    A second run on an unchanged tree (after a time limit, or a commit that changed only its
    message) takes them over; any change of the tree, the base or a setting starts from nothing.
    """

    def __init__(self, runner: BoundedCommands, base: str, settings: str) -> None:
        self._key = f"{runner.git('rev-parse', 'HEAD^{tree}')} {base} {settings}"
        name = runner.git("rev-parse", "--git-path", "rsd-handover-passed.json")
        self._path = runner.root / name
        self._names: set[str] = set()
        if self._path.is_file():
            document = json.loads(self._path.read_text(encoding="utf-8"))
            if document.get("key") == self._key:
                self._names = set(document["passed"])

    def holds(self, name: str) -> bool:
        return name in self._names

    def add(self, name: str) -> None:
        self._names.add(name)

    def write(self) -> None:
        self._path.write_text(
            json.dumps({"key": self._key, "passed": sorted(self._names)}), "utf-8"
        )
