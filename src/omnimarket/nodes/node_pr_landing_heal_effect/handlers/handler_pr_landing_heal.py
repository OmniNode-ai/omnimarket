# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Heals of the landing pass: contract heals (OMN-27684) and window, merge-conflict and autobind heals (OMN-27685).

Every target (a product PR the tick read conflicting at its live head) is healed once per head: a head that made no
progress (``refused`` or ``error``) backs off N, 2N, 4N ticks up to a cap and is tried again when it moves; a head a
lane or worker holds is ``held``; heals past the tick's budget are ``deferred``; a repository whose last ``repo_trip``
heals failed is ``suspended`` so its conflict goes to the conflict worker, with one probe heal once its backoff passed.
A ``running`` or ``healed`` heal is the PR's pending heal at the head it replaced.

``ContractUnionHealPort`` is the heal itself, composed over node_ticket_contract_merge_compute: it takes the PR's
conflicting files from git, refuses any conflict outside ``contracts/*.yaml``, merges each contract's three sides with
the merge node and hands the merged texts to a push port. The settings come in on the request (resolved from the
settings store by the caller) and the memory lives behind ``HealStateStore``; no file on a host holds either.

``window_heal`` heals the conflicting batch windows, on a memory of their own: a refused window is tried again when its
head moves, its backoff passed, or the base advance changed a file the window changes. ``merge_conflict_heal`` heals,
in the same tick, a PR whose merge was refused for conflicts a sibling's merge made, on the contract heal's memory.
``autobind_redrive`` asks the autobind producer again for a PR a batch window declined, once that window merged or
closed, at most the stored cap of times per head.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Protocol

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.operating_limits import LimitsUnreadError
from omnimarket.models.model_contract_heal_conflict import (
    HOOKS_KILLED,
    ConflictedFile,
    ContractMerge,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.autobind_redrive import (
    AUTOBIND_PORT,
    redrive,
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

HEAL_NO_PROGRESS = ("refused", "error")
HEAL_PENDING = ("healed", "running")
LEASE_HOLD = "a landing worker holds its lease"
MAX_DETAIL = 260
CONTRACT_PREFIX = "contracts/"
MERGE_CONFLICT_REFUSAL = (
    "has merge conflicts"  # GitHub's refusal of a head that conflicts its base
)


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
        if request.operation == "contract_heal":
            return self._contract_heal(request)
        if request.operation == "window_heal":
            return self._window_heal(request)
        if request.operation == "merge_conflict_heal":
            return self._merge_conflict_heal(request)
        return self._autobind_redrive(request)

    def _contract_heal(
        self, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult:
        state = request.state.model_copy(deep=True)
        state.memo = {s: e for s, e in state.memo.items() if s in request.targets}
        rows = self._backed_off_heals(request, request.targets, state, prune=True)
        if isinstance(rows, ModelPrLandingHealResult):
            return rows
        return ModelPrLandingHealResult(
            outcomes=rows,
            contract_healed={
                o.subject: o.head_sha
                for o in rows
                if o.outcome in HEAL_PENDING and not o.suspended_repo
            },
            state=state,
        )

    def _merge_conflict_heal(
        self, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult:
        if request.tick_budget_s is None or request.elapsed_s is None:
            raise ValueError("merge_conflict_heal needs elapsed_s and tick_budget_s")
        refused = {
            r.subject.rpartition("/")[2]: r.head_sha
            for r in request.merge_rows
            if r.kind == "merge"
            and r.outcome == "failed"
            and MERGE_CONFLICT_REFUSAL in r.detail
        }
        targets = {
            s: hd
            for s, hd in sorted(refused.items())
            if hd and request.targets.get(s) == hd
        }
        state = request.state.model_copy(deep=True)
        rows: Sequence[ModelHealOutcome] = ()
        if request.elapsed_s + request.settings.budget_s > request.tick_budget_s:
            rows = tuple(
                ModelHealOutcome(
                    subject=s,
                    head_sha=hd,
                    outcome="deferred",
                    detail="merge refused for conflicts this close to the tick budget; the next tick heals it",
                )
                for s, hd in targets.items()
            )
        elif targets:
            healed = self._backed_off_heals(request, targets, state, prune=False)
            if isinstance(healed, ModelPrLandingHealResult):
                return healed
            rows = healed
        return ModelPrLandingHealResult(
            outcomes=tuple(o.model_copy(update={"merge_refused": True}) for o in rows),
            state=state,
        )

    def _backed_off_heals(
        self,
        request: ModelPrLandingHealRequest,
        targets: Mapping[str, str],
        state: ModelHealState,
        *,
        prune: bool,
    ) -> tuple[ModelHealOutcome, ...] | ModelPrLandingHealResult:
        """The contract heal of the due targets under its backoff and repository suspension; a failed result when
        no heal port resolves."""
        settings = request.settings
        due = {
            s: hd
            for s, hd in targets.items()
            if s not in state.memo
            or state.memo[s].head != hd
            or request.tick - state.memo[s].tick
            >= heal_backoff_ticks(state.memo[s].fails, settings)
        }
        go, suspended = self._repo_gate(request, due, state)
        port: HealPort | None = None
        if any(s not in request.holds and s not in request.leased for s in go):
            resolved = self._resolve(HEAL_PORT, "heal", request)
            if isinstance(resolved, ModelPrLandingHealResult):
                return resolved
            port = resolved
        out = self._heal_targets(
            request, go, state.memo, port, kind="contract_heal", base="unread"
        )
        self._repo_record(state, out, request, prune=prune)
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
        return (*marked, *suspended)

    def _window_heal(
        self, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult:
        state = request.state.model_copy(deep=True)
        live = set(request.targets) | set(request.open_subjects)
        state.window_memo = {s: e for s, e in state.window_memo.items() if s in live}
        port: HealPort | None = None
        if any(
            s not in request.holds and s not in request.leased for s in request.targets
        ):
            resolved = self._resolve(HEAL_PORT, "heal", request)
            if isinstance(resolved, ModelPrLandingHealResult):
                return resolved
            port = resolved
        due = {
            s: hd
            for s, hd in request.targets.items()
            if self._window_due(request, s, hd, state.window_memo.get(s), port)
        }
        out = self._heal_targets(
            request,
            due,
            state.window_memo,
            port,
            kind="window_heal",
            base=request.base_head,
        )
        return ModelPrLandingHealResult(outcomes=tuple(out), state=state)

    @staticmethod
    def _window_due(
        request: ModelPrLandingHealRequest,
        subject: str,
        head: str,
        entry: ModelHealEntry | None,
        port: HealPort | None,
    ) -> bool:
        if entry is None or entry.head != head:
            return True
        base = request.base_head
        if not base:  # an unread base head retries nothing
            return False
        waited = request.tick - entry.tick
        if not entry.base or waited >= heal_backoff_ticks(
            entry.fails, request.settings
        ):
            return True
        touches = getattr(port, "base_touches", None)
        return (
            entry.base != base
            and touches is not None
            and touches(subject, entry.base, base, head) is True
        )

    def _autobind_redrive(
        self, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult:
        try:
            state, rows = redrive(
                request, lambda: self._container.get_service(AUTOBIND_PORT)
            )
        except LookupError as exc:
            return self._unresolved("autobind", exc, request)
        except LimitsUnreadError as exc:
            return ModelPrLandingHealResult(
                state=request.state, terminal_failure_cause=str(exc)[:MAX_DETAIL]
            )
        return ModelPrLandingHealResult(outcomes=rows, state=state)

    def _resolve(
        self, protocol: type[Any], name: str, request: ModelPrLandingHealRequest
    ) -> Any:
        """The port, resolved only when an act starts; with none the pass fails, its memory unchanged."""
        try:
            return self._container.get_service(protocol)
        except Exception as exc:
            return self._unresolved(name, exc, request)

    @staticmethod
    def _unresolved(
        name: str, exc: Exception, request: ModelPrLandingHealRequest
    ) -> ModelPrLandingHealResult:
        return ModelPrLandingHealResult(
            state=request.state,
            terminal_failure_cause=f"{name} port unresolved: {type(exc).__name__}: {exc}"[
                :MAX_DETAIL
            ],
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
        memo: dict[str, ModelHealEntry],
        port: HealPort | None,
        *,
        kind: str,
        base: str,
    ) -> list[ModelHealOutcome]:
        settings = request.settings
        out: list[ModelHealOutcome] = []
        spent_s = 0.0
        started = 0
        # a retry of a backed-off head goes after every head never tried, so a refusing window cannot spend the budget
        for short, head in sorted(
            targets.items(), key=lambda kv: (kv[0] in memo, kv[0])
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
                prev = memo.get(short)
                same = prev is not None and prev.head == head
                fails = prev.fails + 1 if prev is not None and same and prev.base else 1
                memo[short] = ModelHealEntry(
                    head=head,
                    base=base,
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
                memo.pop(short, None)
            out.append(
                ModelHealOutcome(
                    kind=kind,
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
        *,
        prune: bool,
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
            if prune:  # only the heal that reads every conflict drops running heals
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

    def base_touches(
        self, subject: str, old_base: str, new_base: str, head: str
    ) -> bool | None:
        """Whether the base advance changed a file ``head`` changes; None when the git side cannot say."""
        read = getattr(self.git, "base_touches", None)
        return None if read is None else read(subject, old_base, new_base, head)


def _is_contract(path: str) -> bool:
    return (
        path.startswith(CONTRACT_PREFIX)
        and path.endswith(".yaml")
        and path.count("/") == 1
    )
