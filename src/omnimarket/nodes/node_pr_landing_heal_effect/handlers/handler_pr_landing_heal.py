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
settings store by the caller) and the memory lives behind ``HealStateStore``; no file on a host holds either.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelHealEntry,
    ModelHealOutcome,
    ModelHealRepoState,
    ModelHealSettings,
    ModelHealState,
    ModelPrLandingHealRequest,
    ModelPrLandingHealResult,
)
from omnimarket.nodes.node_ticket_contract_merge_compute.handlers.handler_ticket_contract_merge import (
    HandlerTicketContractMerge,
)
from omnimarket.nodes.node_ticket_contract_merge_compute.models.model_ticket_contract_merge import (
    EnumTicketContractMergeOutcome,
    ModelTicketContractMergeRequest,
)

HEAL_NO_PROGRESS = ("refused", "error")
HEAL_PENDING = ("healed", "running")
HOOKS_KILLED = "the commit's hooks ran past"
LEASE_HOLD = "a landing worker holds its lease"
MAX_DETAIL = 260
CONTRACT_PREFIX = "contracts/"


class HealPort(Protocol):
    """One heal of one PR head: ``(outcome, detail)``; raises for a failure the handler backs off."""

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]: ...


class HealStateStore(Protocol):
    """The heal's memory between ticks, in the state store or the database."""

    def load(self) -> ModelHealState: ...

    def save(self, state: ModelHealState) -> None: ...


class InMemoryHealStateStore:
    """A store that keeps the state in the process; the test and the shadow run use it."""

    def __init__(self, state: ModelHealState | None = None) -> None:
        self.state = state or ModelHealState()

    def load(self) -> ModelHealState:
        return self.state.model_copy(deep=True)

    def save(self, state: ModelHealState) -> None:
        self.state = state.model_copy(deep=True)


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

    def __init__(
        self,
        port: HealPort,
        store: HealStateStore | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.port = port
        self.store: HealStateStore = store or InMemoryHealStateStore()
        self.clock = clock

    def handle(self, request: ModelPrLandingHealRequest) -> ModelPrLandingHealResult:
        if request.operation != "contract_heal":
            raise ValueError(f"unsupported landing heal operation: {request.operation}")
        state = self.store.load()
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
        out = self._heal_targets(request, go, state)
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
        self.store.save(state)
        rows = (*marked, *suspended)
        return ModelPrLandingHealResult(
            outcomes=rows,
            contract_healed={
                o.subject: o.head_sha
                for o in rows
                if o.outcome in HEAL_PENDING and not o.suspended_repo
            },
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
                try:
                    res = self.port.heal(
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


@dataclass(frozen=True)
class ConflictedFile:
    """One file git reports conflicting between the PR head and its base: its three sides."""

    path: str
    base_text: str
    head_text: str
    base_branch_text: str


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

    def __init__(self, git: ContractGitPort) -> None:
        self.git = git
        self.merge = HandlerTicketContractMerge()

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
            result = self.merge.handle(
                ModelTicketContractMergeRequest(
                    base_text=f.base_text,
                    current_text=f.head_text,
                    incoming_text=f.base_branch_text,
                    source=f.path,
                )
            )
            if result.outcome is not EnumTicketContractMergeOutcome.MERGED:
                why = "; ".join(
                    f"{r.code.value} {r.detail}".strip() for r in result.refusals
                )
                return "refused", f"{f.path}: {why}"[:200]
            merged[f.path] = result.merged_text
        return self.git.push_merge(subject, head_ref, head, base, merged)


def _is_contract(path: str) -> bool:
    return (
        path.startswith(CONTRACT_PREFIX)
        and path.endswith(".yaml")
        and path.count("/") == 1
    )
