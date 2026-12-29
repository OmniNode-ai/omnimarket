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
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from fnmatch import fnmatchcase
from functools import partial
from importlib.resources import files
from pathlib import Path
from typing import NamedTuple
from uuid import uuid4

import yaml
from omnibase_core.models.ticket.model_contract_delivered_by import (
    AC_LABEL_RE,
    ModelContractDeliveredBy,
)
from pydantic import ValidationError

from omnimarket.handlers.declared_setting import declared_setting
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
from omnimarket.nodes.node_dod_verify.services.ac_binding_retirements import (
    resolve_retirements,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    DeliveredBy,
    delivered_by_entries,
    parse_change,
)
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
from omnimarket.nodes.node_rsd_early_check_compute.services.local_parse import (
    UnreadableError,
    read_header,
)
from omnimarket.nodes.node_rsd_early_check_compute.services.local_rules import (
    readable,
    scope_codes,
)
from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdEvidenceReplayPolicy,
    ModelRsdHandoverCheckRequest,
    ModelRsdHandoverCheckResult,
    ModelRsdRepositoryChecks,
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
from omnimarket.occ_contract_pin import canonical_ac_label

Part = tuple[str, Callable[[], list[Red]]]

# A check's ``cwd`` in another checkout of the workspace.
_SIBLING_CWD = re.compile(r"\$\{OMNI_HOME\}/([A-Za-z0-9][A-Za-z0-9_.-]*)(?:/.*)?")
# A command holding one of these is a shell script, not one pytest run to repeat elsewhere.
_SHELL_SYNTAX = re.compile(r"[$`;&|<>\n]")
# ``uv run`` flags that only describe the job's own environment: behind them the
# job interpreter still runs pytest, as it does with no ``uv run`` at all.
_UV_RUN_FLAGS = ("--frozen", "--offline", "--no-sync", "--locked")
# ``uv run`` flags that set the run's environment up, with no value ...
_UV_RUN_ENVIRONMENT_FLAGS = ("--no-project", "--isolated", "--all-extras")
# ... and with one value each, as ``--flag value`` or ``--flag=value``.
_UV_RUN_VALUED_FLAGS = (
    "--with",
    "--with-requirements",
    "--python",
    "--extra",
    "--group",
)


class PytestRun(NamedTuple):
    """The one pytest run a command holds: its own launcher, and its arguments."""

    launcher: tuple[str, ...] | None
    arguments: list[str]


def pytest_run(command: str) -> PytestRun | None:
    """The pytest run a command holds, else None: not one pytest run to repeat.

    ``launcher`` is None when the job interpreter runs pytest itself (a bare
    ``pytest``, ``python [-B] -m pytest``, or ``uv run`` with none of the
    environment flags); with ``uv run`` environment flags it is the command's
    own tokens up to and including ``pytest``.
    """
    if _SHELL_SYNTAX.search(command):
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    launcher: tuple[str, ...] | None = None
    if tokens[:2] == ["uv", "run"]:
        cut, environment = 2, False
        while cut < len(tokens):
            flag = tokens[cut]
            if flag in _UV_RUN_FLAGS:
                cut += 1
            elif flag in _UV_RUN_ENVIRONMENT_FLAGS:
                environment, cut = True, cut + 1
            elif flag.split("=", 1)[0] in _UV_RUN_VALUED_FLAGS:
                environment, cut = True, cut + (1 if "=" in flag else 2)
            else:
                break
        if cut >= len(tokens) or tokens[cut].startswith("-"):
            return None
        if environment:
            launcher = tuple(tokens[:cut])
        tokens = tokens[cut:]
    interpreter: list[str] = []
    if tokens and Path(tokens[0]).name.startswith("python"):
        interpreter = [tokens[0]]
        tokens = tokens[1:]
        if tokens[:1] == ["-B"]:
            interpreter.append("-B")
            tokens = tokens[1:]
        if tokens[:1] != ["-m"]:
            return None
        interpreter.append("-m")
        tokens = tokens[1:]
    if not tokens or tokens[0] != "pytest":
        return None
    return PytestRun(
        None if launcher is None else (*launcher, *interpreter, "pytest"),
        tokens[1:],
    )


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
        unlisted: list[str] = []
        try:
            with dispatch_budget(request.time_limit_s) as budget:
                self._check(request, budget, notes, unlisted)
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
            line=_last_line(verdict, item, " ".join(why.split()), unlisted),
        )

    def pytest_run(self, command: str) -> PytestRun | None:
        return pytest_run(command)

    def replayed(
        self,
        argv: Sequence[str],
        *,
        tree: Path,
        scratch: Path,
        repository: str,
        contract: str,
        env: Mapping[str, str],
    ) -> Sequence[str]:
        """``argv`` with only the environment the evidence job gives a command.

        A new empty home, a workspace holding ``tree`` and the sibling checkouts the contract
        declares, the variables the node contract lists, and ``env``, which the check adds.
        """
        document = (
            files("omnimarket.nodes.node_rsd_handover_check_effect") / "contract.yaml"
        ).read_text(encoding="utf-8")
        policy = ModelRsdEvidenceReplayPolicy.model_validate(
            yaml.safe_load(document)["evidence_replay"]
        )
        home = tempfile.mkdtemp(prefix="home-", dir=scratch)
        workspace = Path(tempfile.mkdtemp(prefix="workspace-", dir=scratch))
        (workspace / repository).symlink_to(tree, target_is_directory=True)
        job_workspace = declared_setting(policy.workspace_env)
        if job_workspace:
            declared = {
                match[1]
                for item in (yaml.safe_load(contract) or {}).get("dod_evidence") or ()
                if isinstance(item, dict)
                for check in item.get("checks") or ()
                if (match := _SIBLING_CWD.fullmatch(str(check.get("cwd"))))
            }
            for name in declared - {repository}:
                (workspace / name).symlink_to(
                    Path(job_workspace) / name, target_is_directory=True
                )
        kept = {name: declared_setting(name) for name in policy.keep_env}
        given = {
            **{name: value for name, value in kept.items() if value},
            **policy.set_env,
            **env,
            "HOME": home,
            policy.workspace_env: str(workspace),
        }
        return ["env", "-i", *(f"{k}={v}" for k, v in given.items()), *argv]

    def _check(
        self,
        request: ModelRsdHandoverCheckRequest,
        budget: DispatchBudget,
        notes: list[str],
        unlisted: list[str],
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
        self._delivers_as_given(request, root / contract, contract, notes, unlisted)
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
                runner,
                base,
                request.checks,
                Path(scratch).resolve(),
                notes,
                self,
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
            _declared_tests(checks, changed),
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
        unlisted: list[str],
    ) -> None:
        """NOT-READY when a given label is neither delivered nor named in ``delivered_by``.

        A ``delivered_by`` entry is the contract's claim and nothing here reads the change it
        names: the closing gate holds the Done write on it. A label delivered beyond the given
        list is named in a note and never stops. Whatever cannot be read is a note and no
        judgment.
        """
        try:
            given, rows, claim_pr = _given_list(request, notes)
            document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            delivered = _delivered_labels(request, document)
            lane = request.job_record.lane if request.job_record else ""
            extra = tuple(label for label in delivered if label not in given)
            if extra:
                peers = _peer_holders(rows, extra, lane, request.ticket)
                notes.append(
                    f"also delivers {', '.join(extra)}, not given to this job"
                    + (f"; {', '.join(peers)}" if peers else "")
                )
            entries, refused = _delivered_by_claims(document)
            present = _present_repository(request.origin_url)
            own = _own_number(request.own_pull_request or claim_pr, present)
            changes: dict[str, tuple[str, ...]] = {}
            for entry in entries:
                repo, number = _full_change(entry.change)
                label = _spell(entry.label)
                changes[label] = (*changes.get(label, ()), f"{repo}#{number}")
            for label in (label for label in delivered if label in changes):
                named = ", ".join(dict.fromkeys(changes[label]))
                notes.append(
                    f"{label} is in delivers and has delivered_by {named}; delivers counts"
                )
            settled = [label for label in delivered if label in given]
            selves: list[str] = []
            for label in (label for label in given if label not in delivered):
                counting, reason = _judge_elsewhere(
                    changes.get(label, ()), present, own
                )
                if counting:
                    reason = f"delivered_by {', '.join(counting)}"
                if reason:
                    unlisted.append(f"{label} absent from delivers; {reason}")
                    settled.append(label)
                else:
                    selves += [
                        f"{label}: delivered_by {change} names this change's own pull "
                        "request and does not count"
                        for change in changes.get(label, ())
                    ]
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
        if all(
            found.verdict.value != "contradiction"
            for found in judge_sets(given, tuple(settled), (), None)
        ):
            return
        missing = tuple(label for label in given if label not in settled)
        notes += unlisted
        lines = [
            f"The job was given {','.join(given)} and {rel} delivers "
            f"{','.join(delivered)}. Deliver every given label, or ask the parent lane "
            "to approve another list.",
            f"To name the change that delivers a label, add to a dod_evidence item of {rel}:",
            "    delivered_by:",
        ]
        for label in missing:
            lines += [f"      - label: {label}", "        change: <owner>/<repo>#<n>"]
        raise NotReadyError(
            f"{rel}:delivers-differs:missing={','.join(missing)}",
            "\n".join((*lines, *refused, *selves)),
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


def _spell(label: str) -> str:
    """A bare label as the closing gate spells it (AC-03a is AC3a); another word as written."""
    word = label.strip()
    if AC_LABEL_RE.match(word) and readable(word):
        return canonical_ac_label(word)
    return word


def _labels_of(cell: str) -> tuple[str, ...]:
    """The labels of a comma list in the closing gate's spelling."""
    words = (word.strip() for word in cell.split(","))
    return tuple(dict.fromkeys(_spell(w) for w in words if w))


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
) -> tuple[tuple[str, ...], tuple[ModelWorkLedgerRowRecord, ...], str]:
    """The list the job was given (the stored CLAIM's, or the parent's last approval of it),
    with the rows of the one answer it was read from and the CLAIM's ``pr=`` cell.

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
        return _labels_of(cell), result.rows, _cell(claim.raw_row, "pr") or ""
    writer = _cell(approval.raw_row, "principal")
    on_claim_host = not record.host or record.host == _cell(claim.raw_row, "host")
    if not writer or not login or writer == login or not on_claim_host:
        raise _UnreadListError(
            "authorised list not read: approval not verifiable, its writer cannot be "
            "told apart from the job's host"
        )
    notes.append("delivers list taken from the parent lane's last approval")
    return (
        _labels_of(_cell(approval.raw_row, "delivers") or ""),
        result.rows,
        _cell(claim.raw_row, "pr") or "",
    )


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


def _strict_delivers(document: dict[str, object]) -> tuple[str, ...]:
    """The contract's explicit list, or ``()`` where it is absent or empty.

    A list that is malformed or names a label twice, in any spelling, is not judged.
    """
    try:
        listed = read_header(document).delivers
    except UnreadableError as exc:
        raise _UnreadListError(f"delivers not judged: {exc}") from exc
    if not listed:
        return ()
    codes = {code.value for code in scope_codes(listed)}
    labels = tuple(_spell(value) for value in listed)
    if "DISTINCT_SCOPE" not in codes or len(set(labels)) != len(labels):
        why = ", ".join(sorted(codes - {"DISTINCT_SCOPE"}))
        raise _UnreadListError(f"delivers not judged: {why or 'a label named twice'}")
    return labels


def _delivered_labels(
    request: ModelRsdHandoverCheckRequest, document: dict[str, object]
) -> tuple[str, ...]:
    """What the contract at HEAD delivers: its list, else every criterion of the live ticket."""
    listed = _strict_delivers(document)
    if listed:
        return listed
    read = BusTicketReader(
        bus_lane=request.ticket_bus_lane,
        timeout_seconds=request.ticket_read_timeout_s,
    ).read(request.ticket)
    labels = tuple(map(_spell, requirements_by_label(read.description or "")))
    if not labels:
        raise _UnreadListError(
            "ticket labels not read: "
            f"{read.unavailable_reason or 'the ticket lists no labelled criterion'}"
        )
    return labels


def _delivered_by_claims(
    document: dict[str, object],
) -> tuple[tuple[DeliveredBy, ...], tuple[str, ...]]:
    """The contract's live ``delivered_by`` entries, and why any raw one does not count.

    Each raw entry is read by Core's model first; a retired (item, label) pair counts no more.
    """
    raw = document.get("dod_evidence")
    items = raw if isinstance(raw, list) else []
    kept: list[dict[str, object]] = []
    refused: list[str] = []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not isinstance(item.get("delivered_by"), list):
            continue
        item_id = str(item.get("id") or f"dod_evidence[{index}]")
        valid: list[object] = []
        for record in item["delivered_by"]:
            try:
                ModelContractDeliveredBy.model_validate(record)
            except ValidationError as exc:
                error = exc.errors()[0]
                where = ".".join(map(str, error["loc"]))
                refused.append(
                    f"{item_id}: a delivered_by entry does not count, {where}: {error['msg']}"
                )
            else:
                valid.append(record)
        kept.append({"id": item_id, "delivered_by": valid})
    retired = {(r.item, _spell(r.label)) for r in resolve_retirements(items).applied}
    live = tuple(
        entry
        for entry in delivered_by_entries(kept)
        if (entry.item_id, _spell(entry.label)) not in retired
    )
    return live, tuple(refused)


def origin_url_of(worktree: Path) -> str:
    """The URL of the worktree's origin, or "" when it has none."""
    done = subprocess.run(
        ["git", "-C", str(worktree), "remote", "get-url", "origin"],
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def repository_of(worktree: Path) -> str:
    """The repository's name from its origin, so a worktree folder may have any name."""
    url = origin_url_of(worktree)
    return url.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")


def _last_line(
    verdict: EnumHandoverVerdict, item: str, why: str, unlisted: list[str]
) -> str:
    """The line printed last. A READY line names what delivers lacks and another change holds."""
    if verdict is EnumHandoverVerdict.NOT_READY:
        return f"RSD-HANDOVER NOT-READY item={item}"
    if verdict is EnumHandoverVerdict.CANNOT_CHECK:
        return f"RSD-HANDOVER CANNOT-CHECK why={why}"
    return "; ".join(("RSD-HANDOVER READY", *unlisted))


def _present_repository(origin_url: str) -> str:
    """``owner/name`` of a git origin URL with a host, else ``""``.

    Accepts scheme://[user@]host[:port]/owner/name and user@host:owner/name, with an optional
    trailing ``.git`` and ``/``. A local path, a file:/// URL or another number of path
    segments names none.
    """
    match = re.fullmatch(
        r"(?:(?!file:)[A-Za-z][A-Za-z0-9+.-]*://[^/]+/|[^/@:\s]+@[^/:\s]+:)"
        r"([^/\s]+)/([^/\s]+?)(?:\.git)?/?",
        origin_url.strip(),
    )
    return f"{match[1]}/{match[2]}" if match else ""


def _full_change(change: str) -> tuple[str, int]:
    """``("owner/repo", n)`` of ``[owner/]repo#n``; a bare repo gets the owner OmniNode-ai."""
    parsed = parse_change(change.strip())
    if parsed is None:
        raise ValueError(f"malformed change reference: {change!r}")
    match = re.fullmatch(r"(?:([^/\s#]+)/)?([^/\s#]+)#(\d+)", parsed)
    if not match:
        raise ValueError(f"malformed change reference: {change!r}")
    owner, repo, number = match.groups()
    return (f"{owner}/{repo}" if owner else f"OmniNode-ai/{repo}", int(number))


def _own_number(source: str, present: str) -> int | None:
    """This repository's one pull request number named in ``source``, else None.

    ``source`` holds references separated by commas or spaces, each read by parse_change.
    Other repositories are ignored, repositories compare without regard to capitals, a
    repeated number counts once, a malformed token holding ``#`` or an empty ``present``
    gives None.
    """
    if not present:
        return None
    numbers: set[int] = set()
    for token in re.split(r"[\s,]+", source.strip()):
        if not token:
            continue
        try:
            repo, number = _full_change(token)
        except Exception:
            if "#" in token:
                return None
            continue
        if repo.casefold() == present.casefold():
            numbers.add(number)
    if len(numbers) == 1:
        return next(iter(numbers))
    return None


def _judge_elsewhere(
    changes: tuple[str, ...], present: str, own: int | None
) -> tuple[tuple[str, ...], str]:
    """The references of one label that count, and why it is not judged when none does.

    Counting references are written owner/repo#n, once each, in order. Another repository than
    ``present`` counts always; this one counts when ``own`` is known and differs, never when
    equal. An empty ``present`` judges nothing: "not judged: origin repository not read". An
    unknown ``own`` for this repository: "not judged: own pull request not named, no pr= cell
    of <present> on the CLAIM and no --pr". The reason is "" when anything counts.
    """
    if not changes:
        return ((), "")
    if not present:
        return ((), "not judged: origin repository not read")
    counted: list[str] = []
    seen: set[str] = set()
    for change in changes:
        try:
            repo, number = _full_change(change)
        except Exception:
            continue
        if repo.casefold() == present.casefold() and (own is None or number == own):
            continue
        key = f"{repo}#{number}"
        if key.casefold() in seen:
            continue
        seen.add(key.casefold())
        counted.append(key)
    if counted:
        return (tuple(counted), "")
    if own is None:
        return (
            (),
            f"not judged: own pull request not named, no pr= cell of {present} "
            "on the CLAIM and no --pr",
        )
    return ((), "")


def _declared_tests(
    checks: ModelRsdRepositoryChecks, changed: list[str]
) -> tuple[str, ...]:
    """The tests declared for every change, then those a changed path triggers, once each."""
    triggered = [
        test
        for entry in checks.tests_on_change
        if any(
            fnmatchcase(path, pattern)
            for path in changed
            for pattern in entry.changed_globs
        )
        for test in entry.tests
    ]
    return tuple(dict.fromkeys((*checks.tests, *triggered)))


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
