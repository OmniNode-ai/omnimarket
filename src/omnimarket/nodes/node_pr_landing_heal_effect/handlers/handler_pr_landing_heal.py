# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract heals of conflicted product PRs on the landing pass (OMN-27684, port unit cheal).

Every target (a product PR the tick read conflicting at its live head) is healed once per head: a head that made no
progress (``refused`` or ``error``) backs off N, 2N, 4N ticks up to a cap and is tried again when it moves; a head a
lane or worker holds is ``held``; heals past the tick's budget are ``deferred``; a repository whose last ``repo_trip``
heals failed is ``suspended`` so its conflict goes to the conflict worker, with one probe heal once its backoff passed.
A ``running`` or ``healed`` heal is the PR's pending heal at the head it replaced.

``ContractUnionHealPort`` is the heal itself, composed over node_ticket_contract_merge_compute: it takes the PR's
conflicting files from git, refuses any conflict outside ``contracts/*.yaml``, merges each contract's three sides with
the merge node and hands the merged texts to a push port. The settings come in on the request (resolved from the
settings store by the caller) and the memory travels on the request and the result.

The landing pass reaches the heal through ``HandlerPrLandingHealPass``:

* ``heal-step`` starts one detached ``heal-run`` and answers at once, so a repair with its hooks never holds up the
  next tick.
* ``heal-run`` is that run. It holds the lock of the state directory, so one repair runs at a time on a host; it picks
  the targets (``HandlerPrLandingHealTargets``) and hands them to the heal, and it appends one record whatever
  happens. An input it cannot read pushes nothing. While the contract's ``push`` switch is off it pushes nothing and
  records what it would do.

Right before a push ``GuardedContractGit`` reads the branch head on the remote again and asks ``before_push``, which
reads every input again; after a push ``after_push`` writes the old and the new head on the change.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.controller_tick_environment import controller_tick_environment
from omnimarket.handlers.ledger_row_grammar import Row, hold_release_state, parse_row
from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.scm.scm_contract_git import LocalCloneContractGit
from omnimarket.handlers.scm.scm_contract_merge_driver import ContractMergeDriver
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.models.model_contract_heal_conflict import (
    HOOKS_KILLED,
    ConflictedFile,
    ContractMerge,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelHealEntry,
    ModelHealOutcome,
    ModelHealRepoState,
    ModelHealSettings,
    ModelHealState,
    ModelPrLandingHealRequest,
    ModelPrLandingHealResult,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal_targets import (
    ModelHealChange,
    ModelHealPassAnswer,
    ModelHealPassRecord,
    ModelHealPassRequest,
    ModelHealPassSettings,
    ModelHealPassTickCommand,
    ModelPrLandingHealTargets,
    ModelPrLandingHealTargetsRequest,
)

NODE_PACKAGE = "omnimarket.nodes.node_pr_landing_heal_effect"
# the module ``python -m`` runs for the step and its detached run
PASS_MODULE = f"{NODE_PACKAGE}.runtime_pr_landing_heal_pass"
# the environment name the PR watcher's readers take its state file from
WATCHER_STATE_ENV = "ONEX_PR_WATCHER_STATE"
OWNER = "OmniNode-ai"
COMMENT_LANE = "landing-contract-heal"
_TICKET = re.compile(r"\bOMN-(\d+)\b", re.IGNORECASE)

HEAL_NO_PROGRESS = ("refused", "error")
HEAL_PENDING = ("healed", "running")
LEASE_HOLD = "a landing worker holds its lease"
MAX_DETAIL = 260
CONTRACT_PREFIX = "contracts/"


class HealPort(Protocol):
    """One heal of one PR head: ``(outcome, detail)``; raises for a failure the handler backs off."""

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]: ...


HEAL_PORT: type[Any] = HealPort


def heal_backoff_ticks(fails: int, settings: ModelHealSettings) -> int:
    """The ticks a head waits after ``fails`` heals in a row made no progress: N, 2N, 4N, ... capped."""
    n = settings.backoff_ticks
    return int(
        min(n * 2 ** max(0, min(fails, 16) - 1), max(settings.backoff_cap_ticks, n))
    )


def heal_failed(row: ModelHealOutcome) -> bool:
    """A heal the repository's own machinery failed (its hooks, a git call past its timeout), not one the PR refused."""
    return row.outcome == "error" or (
        row.outcome == "refused" and HOOKS_KILLED in row.detail
    )


def repo_of(subject: str) -> str:
    return subject.partition("#")[0]


class HandlerPrLandingHeal:
    """EFFECT: heal each due conflicted PR through the injected port, under the heal state store."""

    clock: Callable[[], float] = staticmethod(time.monotonic)

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelPrLandingHealRequest) -> ModelPrLandingHealResult:
        if request.operation != "contract_heal":
            raise ValueError(f"unsupported landing heal operation: {request.operation}")
        state = request.state.model_copy(deep=True)
        settings = request.settings
        state.memo = {s: e for s, e in state.memo.items() if s in request.targets}
        due = {
            s: hd
            for s, hd in request.targets.items()
            if s not in state.memo
            or state.memo[s].head != hd
            or request.tick - state.memo[s].tick
            >= heal_backoff_ticks(state.memo[s].fails, settings)
        }
        go, suspended = self._repo_gate(request, due, state)
        port: HealPort | None = None
        if any(s not in request.holds and s not in request.leased for s in go):
            try:  # resolved only when a heal starts
                port = self._container.get_service(HEAL_PORT)
            except Exception as exc:  # no port: the pass fails, its memory unchanged
                return ModelPrLandingHealResult(
                    state=request.state,
                    terminal_failure_cause=f"heal port unresolved: {type(exc).__name__}: {exc}"[
                        :MAX_DETAIL
                    ],
                )
        out = self._heal_targets(request, go, state, port)
        self._repo_record(state, out, request)
        marked: list[ModelHealOutcome] = []
        for o in out:
            fails = state.repos.get(repo_of(o.subject), ModelHealRepoState()).fails
            if o.outcome == "running" and fails >= settings.repo_trip:
                repo = repo_of(o.subject)
                o = o.model_copy(
                    update={
                        "suspended_repo": True,
                        "detail": f"{o.detail}; {fails} heals in a row failed in {repo}, "
                        "so its conflict goes to the conflict worker meanwhile",
                    }
                )
            marked.append(o)
        rows = (*marked, *suspended)
        return ModelPrLandingHealResult(
            outcomes=rows,
            contract_healed={
                o.subject: o.head_sha
                for o in rows
                if o.outcome in HEAL_PENDING and not o.suspended_repo
            },
            state=state,
        )

    def _repo_gate(
        self,
        request: ModelPrLandingHealRequest,
        due: Mapping[str, str],
        state: ModelHealState,
    ) -> tuple[dict[str, str], list[ModelHealOutcome]]:
        settings = request.settings
        go: dict[str, str] = {}
        rows: list[ModelHealOutcome] = []
        probed: set[str] = set()
        for s, hd in sorted(due.items()):
            repo = repo_of(s)
            r = state.repos.get(repo) or ModelHealRepoState()
            left = (
                r.tick
                + heal_backoff_ticks(r.fails - settings.repo_trip + 1, settings)
                - request.tick
            )
            if (
                r.fails < settings.repo_trip
                or r.running.get(s) == hd
                or s in request.leased
                or s in request.holds
            ):
                go[s] = hd
            elif left <= 0 and repo not in probed:
                probed.add(repo)
                go[s] = hd
            else:
                rows.append(
                    ModelHealOutcome(
                        subject=s,
                        head_sha=hd,
                        outcome="suspended",
                        detail=(
                            f"{r.fails} heals in a row failed in {repo} (last: {r.detail[:120]}); "
                            f"its conflict goes to the conflict worker; a probe heal in {max(left, 1)} ticks"
                        ),
                    )
                )
        return go, rows

    def _heal_targets(
        self,
        request: ModelPrLandingHealRequest,
        targets: Mapping[str, str],
        state: ModelHealState,
        port: HealPort | None,
    ) -> list[ModelHealOutcome]:
        settings = request.settings
        out: list[ModelHealOutcome] = []
        spent_s = 0.0
        started = 0
        # a retry of a backed-off head goes after every head never tried, so a refusing window cannot spend the budget
        for short, head in sorted(
            targets.items(), key=lambda kv: (kv[0] in state.memo, kv[0])
        ):
            start = self.clock()
            held = request.holds.get(short) or (
                LEASE_HOLD if short in request.leased else ""
            )
            if held:
                res: tuple[str, str] = ("held", held)
            elif (
                started and spent_s >= settings.budget_s
            ):  # the first heal always starts, so the queue moves
                res = (
                    "deferred",
                    f"heal budget {settings.budget_s:.0f}s spent ({spent_s:.0f}s on {started}); next tick",
                )
            else:
                started += 1
                assert port is not None  # handle() resolved it: this target is not held
                try:
                    res = port.heal(
                        short,
                        request.head_refs.get(short, ""),
                        head,
                        request.bases.get(short, ""),
                    )
                except (
                    Exception
                ) as exc:  # one heal's failure never stops the tick; the head backs off
                    res = ("error", f"{type(exc).__name__}: {exc}"[:200])
                spent_s += self.clock() - start
            outcome, detail = res
            if outcome in HEAL_NO_PROGRESS:
                prev = state.memo.get(short)
                same = prev is not None and prev.head == head
                fails = prev.fails + 1 if prev is not None and same and prev.base else 1
                state.memo[short] = ModelHealEntry(
                    head=head,
                    base="unread",
                    fails=fails,
                    tick=request.tick,
                    outcome=outcome,
                )
                detail = (
                    f"{detail} [backoff {heal_backoff_ticks(fails, settings)} ticks]"[
                        :MAX_DETAIL
                    ]
                )
            elif outcome in ("healed", "head-moved"):
                state.memo.pop(short, None)
            out.append(
                ModelHealOutcome(
                    subject=short,
                    head_sha=head,
                    outcome=outcome,
                    detail=detail,
                    elapsed_s=round(self.clock() - start, 2),
                )
            )
        return out

    @staticmethod
    def _repo_record(
        state: ModelHealState,
        out: Sequence[ModelHealOutcome],
        request: ModelPrLandingHealRequest,
    ) -> None:
        """Count each repository's heals in a row that failed, in place: a failure adds one, a healed head clears the
        repository, a running heal is kept by head, and a probe that started running makes the next one wait."""
        trip = request.settings.repo_trip
        for o in out:
            repo = repo_of(o.subject)
            r = state.repos.setdefault(repo, ModelHealRepoState())
            if heal_failed(o):
                r.fails += 1
                r.tick = request.tick
                r.detail = o.detail[:200]
                r.running.pop(o.subject, None)
            elif o.outcome == "healed":
                state.repos.pop(repo)
            elif o.outcome == "running":
                if o.subject not in r.running and r.fails >= trip:
                    r.tick = request.tick
                r.running[o.subject] = o.head_sha
            else:
                r.running.pop(o.subject, None)
        for repo in list(state.repos):
            r = state.repos[repo]
            r.running = {
                s: hd for s, hd in r.running.items() if request.targets.get(s) == hd
            }
            if not r.fails and not r.running:
                del state.repos[repo]


class ContractMergePort(Protocol):
    """The three-way merge of one ticket contract (node_ticket_contract_merge_compute)."""

    def merge(
        self, *, base_text: str, current_text: str, incoming_text: str, source: str
    ) -> ContractMerge: ...


class ContractGitPort(Protocol):
    """The git side of one contract heal."""

    def conflicts(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> Sequence[ConflictedFile]: ...

    def push_merge(
        self,
        subject: str,
        head_ref: str,
        head: str,
        base: str,
        merged: Mapping[str, str],
    ) -> tuple[str, str]: ...


class ContractUnionHealPort:
    """Heal one PR whose only conflicts are append-only ticket contracts, over node_ticket_contract_merge_compute."""

    def __init__(self, git: ContractGitPort, merge: ContractMergePort) -> None:
        self.git = git
        self.merge = merge

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        files = list(self.git.conflicts(subject, head_ref, head, base))
        if not files:
            return "refused", "no conflicting file read at this head"
        outside = [f.path for f in files if not _is_contract(f.path)]
        if outside:
            return (
                "refused",
                f"conflict outside contracts/*.yaml: {', '.join(outside)}"[:200],
            )
        merged: dict[str, str] = {}
        for f in files:
            result = self.merge.merge(
                base_text=f.base_text,
                current_text=f.head_text,
                incoming_text=f.base_branch_text,
                source=f.path,
            )
            if result.merged_text is None:
                return "refused", result.refusal[:200]
            merged[f.path] = result.merged_text
        return self.git.push_merge(subject, head_ref, head, base, merged)


def _is_contract(path: str) -> bool:
    return (
        path.startswith(CONTRACT_PREFIX)
        and path.endswith(".yaml")
        and path.count("/") == 1
    )


class GuardedContractGit(LocalCloneContractGit):
    """The heal's git side on the landing pass: right before the push it reads the branch head on the remote again and
    asks ``before_push`` whether anything may still be pushed; after a push it tells ``after_push`` both heads."""

    def __init__(
        self,
        repos_root: Path,
        *,
        before_push: Callable[[str, str], str],
        after_push: Callable[[str, str, str], str],
        read_timeout_s: float,
        commit_timeout_s: float,
        push_timeout_s: float,
    ) -> None:
        super().__init__(
            repos_root,
            read_timeout_s=read_timeout_s,
            commit_timeout_s=commit_timeout_s,
            push_timeout_s=push_timeout_s,
        )
        self.before_push = before_push
        self.after_push = after_push
        self._target = ("", "")

    def push_merge(
        self,
        subject: str,
        head_ref: str,
        head: str,
        base: str,
        merged: Mapping[str, str],
    ) -> tuple[str, str]:
        self._target = (subject, head)
        return super().push_merge(subject, head_ref, head, base, merged)

    def _push(self, tree: Path, head_ref: str, count: int) -> tuple[str, str]:
        subject, head = self._target
        listed = self._git(tree, "ls-remote", "origin", f"refs/heads/{head_ref}")
        live = listed.stdout.partition("\t")[0]
        if live != head:
            return "head-moved", f"{head_ref} is at {live[:12]}, not {head[:12]}"
        if why := self.before_push(subject, head):
            return "held", why
        outcome, detail = super()._push(tree, head_ref, count)
        if outcome == "healed":
            new = self._git(tree, "rev-parse", "HEAD").stdout.strip()
            detail = f"{detail}: {head} to {new}{self.after_push(subject, head, new)}"
        return outcome, detail


def _contract() -> dict[str, Any]:
    text = resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


async def heal_container(
    repos_root: Path,
    *,
    before_push: Callable[[str, str], str] | None = None,
    after_push: Callable[[str, str, str], str] | None = None,
) -> ModelONEXContainer:
    """The container the heal handler resolves its port from. With ``before_push`` and ``after_push`` the git side
    asks before it pushes and tells what it pushed."""
    limits = _contract()["git_limits"]
    timeouts = {
        name: float(limits[name])
        for name in ("read_timeout_s", "commit_timeout_s", "push_timeout_s")
    }
    git: LocalCloneContractGit = (
        GuardedContractGit(
            repos_root, before_push=before_push, after_push=after_push, **timeouts
        )
        if before_push is not None and after_push is not None
        else LocalCloneContractGit(repos_root, **timeouts)
    )
    container = ModelONEXContainer()
    await container.service_registry.register_instance(
        HEAL_PORT,
        ContractUnionHealPort(
            git, ContractMergeDriver(timeout_s=timeouts["read_timeout_s"])
        ),
    )
    return container


@dataclass
class _Named:
    """The pull requests, tickets and repositories that rows name, and whether a row names everything."""

    prs: set[str] = field(default_factory=set)
    tickets: set[str] = field(default_factory=set)
    repositories: set[str] = field(default_factory=set)
    everything: bool = False

    def add(self, row: Row) -> None:
        self.prs |= {_pr_key(p) for p in _values(row, "pr")}
        self.tickets |= {t.upper() for t in _values(row, "ticket")}

    def covers(self, subject: str, tickets: set[str]) -> bool:
        return (
            self.everything
            or subject.lower() in self.prs
            or _subject_repo(subject) in self.repositories
            or bool(tickets & self.tickets)
        )


class HandlerPrLandingHealTargets:
    """COMPUTE: pick the heal targets from the watcher's changes, the ledger, the PR claims and the worker leases."""

    def handle(
        self, request: ModelPrLandingHealTargetsRequest
    ) -> ModelPrLandingHealTargets:
        lane_rows = _parsed(
            request.lane_rows, frozenset({"CLAIM", "STATUS", "TERMINAL"})
        )
        excluded = _excluded(lane_rows, request.never_lanes)
        live = _live(lane_rows)
        held = _holds(request.hold_rows)
        claimed = {_pr_key(p) for p in request.claimed_prs}
        leases = {_pr_key(p) for p in request.leased}
        targets: dict[str, str] = {}
        head_refs: dict[str, str] = {}
        bases: dict[str, str] = {}
        holds: dict[str, str] = {}
        leased: list[str] = []
        skipped: Counter[str] = Counter()
        for change in request.changes:
            subject = change.subject
            tickets = {
                f"OMN-{n}" for n in _TICKET.findall(f"{change.title} {change.head_ref}")
            }
            why = _not_a_target(change, request)
            if not why and excluded.covers(subject, tickets):
                why = "another session's change"
            if why:
                skipped[why] += 1
                continue
            targets[subject] = change.head_sha
            head_refs[subject] = change.head_ref
            bases[subject] = change.base
            if held.covers(subject, tickets):
                holds[subject] = "a ledger HOLD covers it"
            elif subject.lower() in live.prs:
                holds[subject] = "a live lane names it"
            elif tickets & live.tickets:
                holds[subject] = "a live lane names its ticket"
            elif subject.lower() in claimed:
                holds[subject] = "a live unit holds its PR claim"
            elif subject.lower() in leases:
                leased.append(subject)
        return ModelPrLandingHealTargets(
            targets=targets,
            head_refs=head_refs,
            bases=bases,
            holds=holds,
            leased=tuple(leased),
            skipped=dict(skipped),
        )


def _not_a_target(
    change: ModelHealChange, request: ModelPrLandingHealTargetsRequest
) -> str:
    if change.merge_state != "DIRTY":
        return "not conflicting"
    if _subject_repo(change.subject) not in {r.lower() for r in request.repositories}:
        return "repository out of scope"
    if change.author not in request.authors:
        return "another author"
    if change.queued:
        return "in a merge queue"
    if change.checks_sha != change.head_sha or not change.total_checks:
        return "checks not read at this head"
    if change.verdict != "GREEN" or change.red_checks or change.pending_checks:
        return "not green"
    if not change.head_ref or not change.base:
        return "no branch read"
    return ""


def _subject_repo(subject: str) -> str:
    return subject.partition("#")[0].lower()


def _pr_key(value: str) -> str:
    """``owner/repo#n`` or ``repo#n``, as ``repo#n`` in lower case."""
    return value.strip().rpartition("/")[2].lower()


def _values(row: Row, key: str) -> list[str]:
    return [
        item.strip()
        for value in row.fields.get(key, [])
        for item in value.split(",")
        if item.strip()
    ]


def _parsed(lines: tuple[str, ...], types: frozenset[str]) -> list[Row]:
    return [row for line in lines if (row := parse_row(line, types=types))]


def _live(rows: list[Row]) -> _Named:
    """What every lane's CLAIM and STATUS rows name since that lane's last TERMINAL."""
    since: dict[str, list[Row]] = {}
    for row in sorted(rows, key=lambda r: r.stamp):
        lane = row.value("lane") or ""
        if row.row_type == "TERMINAL":
            since.pop(lane, None)
        else:
            since.setdefault(lane, []).append(row)
    named = _Named()
    for found in since.values():
        for row in found:
            named.add(row)
    return named


def _excluded(rows: list[Row], prefixes: tuple[str, ...]) -> _Named:
    """What any row of an excluded session, or of a lane it sent, names; ending the lane does not end this."""
    named = _Named()
    for row in rows:
        lanes = (row.value("lane") or "", row.value("parent") or "")
        if any(lane.startswith(prefix) for lane in lanes for prefix in prefixes):
            named.add(row)
    return named


def _holds(lines: tuple[str, ...]) -> _Named:
    """What a HOLD still in force covers: its pull requests; else its repository and ticket; else, when it names no
    target at all, everything. A HOLD of a lab surface that names no pull request covers no change."""
    rows = _parsed(lines, frozenset({"HOLD", "RELEASE"}))
    releases = [r for r in rows if r.row_type == "RELEASE"]
    named = _Named()
    for row in rows:
        if row.row_type != "HOLD":
            continue
        released, freed = hold_release_state(row, releases)
        if released:
            continue
        if prs := _values(row, "pr"):
            named.prs |= {_pr_key(p) for p in prs} - {_pr_key(f) for f in freed}
        elif not row.value("surface"):
            repos = {_pr_key(r) for r in _values(row, "repo")}
            tickets = {t.upper() for t in _values(row, "ticket")}
            named.repositories |= repos
            named.tickets |= tickets
            named.everything |= not repos and not tickets
    return named


class ProtocolHealPassHost(Protocol):
    """The host the pass runs on: every input of one heal pass and what the pass writes off this host. A read that
    cannot be made raises; an unread input is never an empty one."""

    def priority(self) -> ModelLandingPriority: ...

    def watcher_state(self) -> str:
        """The text of the PR watcher's state file."""
        ...

    def lease_state(self) -> str:
        """The text of the landing controller's state file, which lists its worker leases."""
        ...

    def claim_records(self) -> tuple[str, ...]:
        """The text of each file of the PR claim registry."""
        ...

    def ledger_rows(
        self, *, reader: str, window_hours: int, kinds: tuple[str, ...]
    ) -> tuple[str, ...]: ...

    def post_comment(self, subject: str, body: str) -> None:
        """Write a comment on the pull request ``repo#n``."""
        ...

    def state_directory(self, relative: str) -> Path: ...

    def start_run(self, tick: int) -> None:
        """Start one detached repair run; raise when none can be started."""
        ...


class ProtocolLandingHeal(Protocol):
    def handle(
        self, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult: ...


# A Protocol is the container's service key; it is never instantiated here.
HOST_PROTOCOL: type[Any] = ProtocolHealPassHost
HEAL_PROTOCOL: type[Any] = ProtocolLandingHeal
LEASE_HELD = "a landing worker holds its lease"


class HandlerPrLandingHealPass:
    """EFFECT: start one detached repair run, or be that run."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelHealPassRequest) -> ModelHealPassAnswer:
        try:
            host: ProtocolHealPassHost = self._container.get_service(HOST_PROTOCOL)
        except Exception as exc:  # no host: nothing is started and nothing is pushed
            return ModelHealPassAnswer(
                status="not_run",
                detail=f"heal pass host unresolved: {type(exc).__name__}",
            )
        settings = self.pass_settings()
        if request.verb == "heal-step":
            return self.heal_step(host, settings, tick=request.tick)
        return self.heal_run(host, settings, tick=request.tick)

    @staticmethod
    def pass_settings() -> ModelHealPassSettings:
        return ModelHealPassSettings.model_validate(_contract()["landing_pass_step"])

    def heal_step(
        self,
        host: ProtocolHealPassHost,
        settings: ModelHealPassSettings,
        *,
        tick: int,
    ) -> ModelHealPassAnswer:
        """Start one detached repair run, unless one is running; answer at once with the previous record."""
        directory = host.state_directory(settings.state_directory)
        with _lock(directory) as free:
            if not free:
                return ModelHealPassAnswer(
                    status="running", detail="a repair run holds the lock"
                )
        try:
            host.start_run(tick)
        except Exception as exc:  # the answer says why; the pass goes on
            return ModelHealPassAnswer(
                status="not_run", detail=f"no run started: {type(exc).__name__}"
            )
        records = directory / "records.jsonl"
        try:
            last = records.read_text("utf-8").splitlines()[-1:]
            record = ModelHealPassRecord.model_validate_json(last[0]) if last else None
        except FileNotFoundError:
            record = None
        except (OSError, ValueError) as exc:
            return ModelHealPassAnswer(
                status="started",
                detail=f"the last record is unreadable: {type(exc).__name__}",
            )
        return ModelHealPassAnswer(status="started", record=record)

    def heal_run(
        self,
        host: ProtocolHealPassHost,
        settings: ModelHealPassSettings,
        *,
        tick: int,
    ) -> ModelHealPassAnswer:
        """One repair run under the lock. Every path that starts writes its record."""
        directory = host.state_directory(settings.state_directory)
        with _lock(directory) as free:
            if not free:
                return ModelHealPassAnswer(
                    status="running", detail="a repair run holds the lock"
                )
            try:
                record = self._heal_once(host, settings, directory, tick=tick)
            except Exception as exc:
                record = _record("error", detail=f"{type(exc).__name__}: {exc}")
            with (directory / "records.jsonl").open("a", encoding="utf-8") as out:
                out.write(record.model_dump_json() + "\n")
        return ModelHealPassAnswer(status=record.status, record=record)

    def _heal_once(
        self,
        host: ProtocolHealPassHost,
        settings: ModelHealPassSettings,
        directory: Path,
        *,
        tick: int,
    ) -> ModelHealPassRecord:
        try:
            picked = self.pick(host, settings)
        except Exception as exc:  # an unread input is never an empty one
            return _record("unread", detail=f"{type(exc).__name__}: {exc}")
        held = len(picked.holds) + len(picked.leased)
        counts: dict[str, Any] = {
            "targets": len(picked.targets),
            "held": held,
            "skipped": picked.skipped,
        }
        if not settings.push:
            rows = tuple(
                (subject, "held", why)
                if (why := picked.holds.get(subject) or _leased(picked, subject))
                else (subject, "shadow", f"would heal at {head[:12]}; push is off")
                for subject, head in sorted(picked.targets.items())
            )
            return _record("shadow", rows=rows, **counts)
        state_file = directory / "state.json"
        state = (
            ModelHealState.model_validate_json(state_file.read_text(encoding="utf-8"))
            if state_file.is_file()
            else ModelHealState()
        )
        heal: ProtocolLandingHeal = self._container.get_service(HEAL_PROTOCOL)
        result = heal.handle(
            ModelPrLandingHealRequest(
                operation="contract_heal",
                tick=tick,
                targets=picked.targets,
                head_refs=picked.head_refs,
                bases=picked.bases,
                holds=picked.holds,
                leased=picked.leased,
                state=state,
            )
        )
        partial = state_file.with_suffix(".partial")
        partial.write_text(result.state.model_dump_json() + "\n", encoding="utf-8")
        partial.replace(state_file)
        return _record(
            "error" if result.terminal_failure_cause else "ran",
            detail=result.terminal_failure_cause or "",
            rows=tuple((o.subject, o.outcome, o.detail) for o in result.outcomes),
            **counts,
        )

    def pick(
        self, host: ProtocolHealPassHost, settings: ModelHealPassSettings
    ) -> ModelPrLandingHealTargets:
        """Read every input of the host now and pick the targets; raises when one cannot be read."""
        priority = host.priority()
        now = datetime.now(UTC)
        window = priority.hold_window_hours
        lane_rows = host.ledger_rows(
            reader=settings.ledger_reader,
            window_hours=window,
            kinds=("CLAIM", "STATUS", "TERMINAL"),
        )
        hold_rows = host.ledger_rows(
            reader=settings.ledger_reader,
            window_hours=window,
            kinds=("HOLD", "RELEASE"),
        )
        picker = HandlerPrLandingHealTargets()
        return picker.handle(
            ModelPrLandingHealTargetsRequest(
                changes=_changes(
                    host.watcher_state(),
                    now=now,
                    max_age_s=priority.state_max_age_seconds,
                ),
                authors=priority.authors,
                repositories=tuple(priority.repositories),
                lane_rows=lane_rows,
                hold_rows=hold_rows,
                claimed_prs=_live_claims(
                    host.claim_records(), window_hours=window, now=now
                ),
                leased=tuple(
                    str(lease["pr"])
                    for lease in json.loads(host.lease_state())["leases"]
                ),
                never_lanes=settings.never_lanes,
            )
        )

    def before_push(self, subject: str, head: str) -> str:
        """Why nothing may be pushed to ``subject`` now, or ''. Every input is read again."""
        try:
            host: ProtocolHealPassHost = self._container.get_service(HOST_PROTOCOL)
            picked = self.pick(host, self.pass_settings())
        except Exception as exc:
            return f"the inputs were not read again before the push: {type(exc).__name__}: {exc}"[
                :200
            ]
        if picked.targets.get(subject) != head:
            return "it is no longer a target at this head"
        return picked.holds.get(subject) or _leased(picked, subject)

    def after_push(self, subject: str, old_head: str, new_head: str) -> str:
        """Write both heads on the change; a comment that fails never undoes the push, so it is only reported."""
        body = (
            "Contract heal: the base branch was merged into this change to resolve conflicts in its ticket "
            f"contracts only.\n\nOld head: `{old_head}`\nNew head: `{new_head}`\n\nAn earlier acceptance of the "
            "old head counts again only after a short reading of the join."
        )
        try:
            host: ProtocolHealPassHost = self._container.get_service(HOST_PROTOCOL)
            host.post_comment(subject, body)
        except Exception as exc:
            return f"; the note was not posted: {type(exc).__name__}: {exc}"[:200]
        return ""


@contextlib.contextmanager
def _lock(directory: Path) -> Iterator[bool]:
    """Take the state directory's lock without waiting; yields whether it was free."""
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


def _record(status: str, *, detail: str = "", **fields: Any) -> ModelHealPassRecord:
    return ModelHealPassRecord(
        status=status,
        at=datetime.now(UTC).isoformat(timespec="seconds"),
        detail=detail[:300],
        **fields,
    )


def _leased(picked: ModelPrLandingHealTargets, subject: str) -> str:
    return LEASE_HELD if subject in picked.leased else ""


def _changes(
    text: str, *, now: datetime, max_age_s: int
) -> tuple[ModelHealChange, ...]:
    """The open changes of the PR watcher's state; raises past its age or when it cannot be read."""
    state = json.loads(text)
    age = (now - datetime.fromisoformat(state["last_tick"])).total_seconds()
    if age > max_age_s:
        raise ValueError(f"the PR watcher state is {age:.0f}s old, over {max_age_s}s")
    found: list[ModelHealChange] = []
    for subject, record in state["prs"].items():
        facts = record["facts"]
        if facts["state"] != "OPEN":
            continue
        checks = record.get("ci") or {}
        found.append(
            ModelHealChange(
                subject=subject,
                head_sha=facts["head_sha"],
                head_ref=facts.get("head_ref") or "",
                base=facts.get("base") or "",
                author=facts.get("author") or "",
                title=facts.get("title") or "",
                draft=facts["draft"],
                queued=bool(record.get("queued")),
                merge_state=(record.get("review") or {}).get("merge_state") or "",
                checks_sha=checks.get("sha") or "",
                red_checks=len(checks.get("red") or ()),
                pending_checks=len(checks.get("pending") or ()),
                total_checks=checks.get("total") or 0,
                verdict=checks.get("verdict") or "",
            )
        )
    return tuple(found)


def _live_claims(
    texts: tuple[str, ...], *, window_hours: int, now: datetime
) -> tuple[str, ...]:
    """The pull requests under a claim of the registry heard from within the hold window. A file that cannot be read
    raises."""
    oldest = now - timedelta(hours=window_hours)
    live: list[str] = []
    for text in texts:
        claim = json.loads(text)
        heard = claim.get("last_heartbeat_at") or claim["claimed_at"]
        if datetime.fromisoformat(heard) >= oldest:
            live.append(str(claim["pr_key"]))
    return tuple(live)


class ControllerHealPassHost:
    """``ProtocolHealPassHost`` on the host that runs the landing pass."""

    def __init__(
        self, environ: Mapping[str, str], settings: ModelHealPassSettings
    ) -> None:
        self._environ = dict(environ)
        self._settings = settings

    def priority(self) -> ModelLandingPriority:
        from omnimarket.handlers.overlay_store.customer_path_settings import (
            load_store_setting,
        )
        from omnimarket.handlers.overlay_store.declared_source import (
            resolve_lane_overlay_store,
        )

        lane = resolve_lane_overlay_store(self._environ)
        return load_store_setting(
            "landing_priority",
            ModelLandingPriority,
            self._environ,
            store=None if lane is None else lane.store,
        )

    def _under_registry_root(self, override: str, *parts: str) -> Path:
        if declared := self._environ.get(override):
            return Path(declared)
        if root := self._environ.get("OMNI_HOME"):
            return Path(root).joinpath(*parts)
        raise ValueError(f"neither {override} nor OMNI_HOME is declared")

    def watcher_state(self) -> str:
        return self._under_registry_root(
            WATCHER_STATE_ENV, ".claude_scratch", "pr-watcher", "state.json"
        ).read_text(encoding="utf-8")

    def lease_state(self) -> str:
        declared = self._environ.get(self._settings.controller_state_env)
        directory = (
            Path(declared)
            if declared
            else self.state_directory(self._settings.controller_state_directory)
        )
        return (directory / "state.json").read_text(encoding="utf-8")

    def claim_records(self) -> tuple[str, ...]:
        if state := self._environ.get("ONEX_STATE_DIR"):
            fallback = Path(state) / "pr-queue" / "claims"
            directory = Path(self._environ.get("ONEX_PR_CLAIMS_DIR") or fallback)
        else:
            directory = self._under_registry_root(
                "ONEX_PR_CLAIMS_DIR", ".onex_state", "pr-queue", "claims"
            )
        # a registry nobody has claimed in yet has no directory; the "dispatch:" files claim no pull request
        return tuple(
            path.read_text(encoding="utf-8")
            for path in sorted(directory.glob("*.json"))
            if not path.name.startswith("dispatch:")
        )

    def ledger_rows(
        self, *, reader: str, window_hours: int, kinds: tuple[str, ...]
    ) -> tuple[str, ...]:
        return SubprocessLedgerRowsReader(self._environ).rows(
            reader=reader, window_hours=window_hours, kinds=kinds
        )

    def post_comment(self, subject: str, body: str) -> None:
        """Post through ``onex scm pr-comment``, the write node's typed command over the bus."""
        priority = self.priority()
        done = subprocess.run(
            [
                sys.executable,
                "-m",
                "omnibase_core.cli.cli_commands",
                "scm",
                "pr-comment",
                f"{OWNER}/{subject}",
                "--body",
                body,
                "--bus-lane",
                priority.bus_lane,
                "--lane",
                COMMENT_LANE,
                "--timeout-s",
                str(priority.bus_timeout_seconds),
            ],
            env=self._environ,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            # the command's own limit ends it first
            timeout=float(priority.bus_timeout_seconds + priority.bus_timeout_seconds),
            check=False,
        )
        if done.returncode != 0:
            raise RuntimeError(
                f"onex scm pr-comment exited {done.returncode}: {(done.stderr or done.stdout).strip()[-160:]}"
            )

    def state_directory(self, relative: str) -> Path:
        return Path(self._environ["HOME"]) / relative

    def start_run(self, tick: int) -> None:
        override = self._environ.get(self._settings.tick_command_env, "").strip()
        path = (
            Path(override)
            if override
            else self.state_directory(self._settings.tick_command)
        )
        command = ModelHealPassTickCommand.model_validate_json(
            path.read_text(encoding="utf-8")
        )
        directory = self.state_directory(self._settings.state_directory)
        scratch = directory / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        with (directory / "run.log").open("a", encoding="utf-8") as log:
            subprocess.Popen(
                [sys.executable, "-m", PASS_MODULE, "heal-run", "--tick", str(tick)],
                env={
                    **self._environ,
                    **controller_tick_environment(command.env_files, command.env),
                    "HOME": self._environ["HOME"],
                    "TMPDIR": str(scratch),
                },
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
                cwd=directory,
            )


def register_pass_services(
    container: ModelONEXContainer,
    *,
    host: ProtocolHealPassHost,
    runner: ProtocolLandingHeal | None,
) -> None:
    """Register what the heal's step resolves. With no runner, a run that would push records an error."""

    async def register() -> None:
        registry = container.service_registry
        await registry.register_instance(HOST_PROTOCOL, host)
        if runner is not None:
            await registry.register_instance(HEAL_PROTOCOL, runner)

    asyncio.run(register())


def wire_pass(
    container: ModelONEXContainer,
    environ: Mapping[str, str],
    *,
    before_push: Callable[[str, str], str],
    after_push: Callable[[str, str, str], str],
) -> None:
    """Wire the heal's step to this host; its heal asks the step again right before a push."""
    runner = None
    if root := environ.get("OMNI_HOME"):
        ports = asyncio.run(
            heal_container(Path(root), before_push=before_push, after_push=after_push)
        )
        runner = HandlerPrLandingHeal(ports)
    host = ControllerHealPassHost(environ, HandlerPrLandingHealPass.pass_settings())
    register_pass_services(container, host=host, runner=runner)


def heal_pass_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onex-pr-landing-heal-pass")
    parser.add_argument("verb", choices=("heal-step", "heal-run"))
    parser.add_argument("--tick", type=int, default=0, help="heal-run: the tick")
    args = parser.parse_args(argv)
    tick = args.tick
    if args.verb == "heal-step":
        tick = int(json.loads(sys.stdin.read()).get("tick") or 0)
    else:
        os.umask(0o077)
    container = ModelONEXContainer()
    step = HandlerPrLandingHealPass(container)
    wire_pass(
        container,
        process_environment(),
        before_push=step.before_push,
        after_push=step.after_push,
    )
    answer = step.handle(ModelHealPassRequest(verb=args.verb, tick=tick))
    sys.stdout.write(answer.model_dump_json() + "\n")
    return 0
