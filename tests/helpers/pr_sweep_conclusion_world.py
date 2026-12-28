# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An invented merge round around the real PR lifecycle orchestrator.

Stand-ins replace inventory, triage, reducer, arm gate, merge, the read after the
round, fix and worktree clean-up. No network, no GitHub and no broker.

The merge and read stand-ins build the typed records when those exist and plain
objects with today's fields when they do not, so a round also runs against the
handler before the change and fails on what it concludes.
"""

from __future__ import annotations

import importlib
import inspect
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import yaml

from omnimarket.events.pr_arm_gate import EnumArmDecision
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_result import (
    ModelPrMergeResult,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers import (
    handler_pr_lifecycle_orchestrator as orchestrator_module,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.protocols.protocol_sub_handlers import (
    EnumPrCategory,
    EnumReducerIntent,
    FixResult,
    InventoryResult,
    PrRecord,
    PrTriageResult,
    ReducerIntent,
    ReducerResult,
    TriageRecord,
)
from omnimarket.nodes.pr_ledger_native import EnumPrLedgerConclusion

RealOrchestrator = orchestrator_module.HandlerPrLifecycleOrchestrator
StartCommand = orchestrator_module.ModelPrLifecycleStartCommand

REPO = "acme-test/widget"
OTHER_REPO = "acme-test/gadget"
MERGED_AT = "2030-01-02T03:04:05Z"
TARGET = "trunk"

_RECONCILE_CONTRACT = (
    Path(orchestrator_module.__file__).resolve().parents[2]
    / "node_pr_watcher_closure_reconcile_effect"
    / "contract.yaml"
)


def read_batch_size() -> int:
    contract = yaml.safe_load(_RECONCILE_CONTRACT.read_text(encoding="utf-8"))
    return int(contract["policy"]["batch_size"])


@dataclass(frozen=True)
class Change:
    """One invented change: what the merge step does and what the read says."""

    number: int
    repo: str = REPO
    # what the merge stand-in answers
    action: str = "enqueued"
    node_id: str | None = "auto"
    error: str | None = None
    withheld_by_arm_gate: bool = False
    raises: bool = False
    answers_as: tuple[str, int] | None = None
    # inventory
    base_ref: str = TARGET
    # what the read stand-in answers after the merge step
    state: str = "MERGED"
    merged_at: str | None = MERGED_AT
    read_repo: str | None = "same"
    read_number: int | None = 0
    read_target: str | None = TARGET
    read_missing: bool = False

    @property
    def key(self) -> tuple[str, int]:
        return (self.repo, self.number)

    @property
    def the_node_id(self) -> str | None:
        if self.node_id == "auto":
            return f"PR_{self.repo.rsplit('/', 1)[-1]}_{self.number}"
        return self.node_id


@dataclass
class Trace:
    events: list[str] = field(default_factory=list)
    merge_calls: list[tuple[str, int]] = field(default_factory=list)
    read_calls: list[list[str]] = field(default_factory=list)
    prunes: list[tuple[str, int]] = field(default_factory=list)


def _node_state(node_id: str, change: Change, merged: bool) -> Any:
    models = importlib.import_module(
        "omnimarket.nodes.node_pr_watcher_closure_reconcile_effect"
        ".models.model_pr_watcher_closure_reconcile"
    )
    values: dict[str, Any] = {
        "node_id": node_id,
        "state": change.state if merged else "OPEN",
        "merged_at": change.merged_at if merged else None,
        "closed_at": None,
        "repository": change.repo if change.read_repo == "same" else change.read_repo,
        "pr_number": change.number if change.read_number == 0 else change.read_number,
        "base_ref_name": change.read_target,
    }
    if "base_ref_name" not in models.ModelPrNodeState.model_fields:
        return SimpleNamespace(**values)
    # A time or state the typed record cannot hold is not this stand-in's subject.
    return models.ModelPrNodeState(**values)


class MergeStandIn:
    def __init__(self, changes: dict[tuple[str, int], Change], trace: Trace) -> None:
        self._changes = changes
        self._trace = trace

    async def handle(self, command: Any) -> Any:
        key = (command.repo, command.pr_number)
        change = self._changes[key]
        self._trace.merge_calls.append(key)
        self._trace.events.append("merge")
        if change.raises:
            raise RuntimeError("invented merge failure")
        repo, number = change.answers_as or key
        common: dict[str, Any] = {
            "correlation_id": command.correlation_id,
            "pr_number": number,
            "repo": repo,
            "merge_action": f"invented answer {change.action}",
            "error": change.error,
            "completed_at": datetime.now(tz=UTC),
        }
        if "action" in ModelPrMergeResult.model_fields:
            return ModelPrMergeResult(
                action=change.action, node_id=change.the_node_id, **common
            )
        # Today's effect: merged is true for every accepted request except an
        # entry that was already queued.
        return SimpleNamespace(
            merged=change.action
            in ("merged_now", "enqueued", "auto_merge_armed", "preview"),
            action=change.action,
            node_id=change.the_node_id,
            **common,
        )


class ReadStandIn:
    """Says OPEN until every merge call of the round has been made."""

    def __init__(
        self,
        changes: dict[tuple[str, int], Change],
        trace: Trace,
        fail_calls: tuple[int, ...] = (),
    ) -> None:
        self._changes = changes
        self._trace = trace
        self._fail_calls = fail_calls

    def read_states(self, node_ids: Sequence[str]) -> dict[str, Any]:
        ids = list(node_ids)
        self._trace.read_calls.append(ids)
        self._trace.events.append("read")
        if len(self._trace.read_calls) in self._fail_calls:
            raise RuntimeError("invented GraphQL failure")
        by_id = {c.the_node_id: c for c in self._changes.values() if c.the_node_id}
        merged = bool(self._trace.merge_calls)
        out: dict[str, Any] = {}
        for node_id in ids:
            change = by_id.get(node_id)
            if change is None or change.read_missing:
                out[node_id] = None
            else:
                out[node_id] = _node_state(node_id, change, merged)
        return out


class _Triage:
    def __init__(self, records: tuple[TriageRecord, ...]) -> None:
        self.records = records

    async def handle(self, request: Any) -> PrTriageResult:
        return PrTriageResult(
            classified=self.records, green_count=len(self.records), non_green_count=0
        )


class _Reducer:
    def __init__(self, intents: tuple[ReducerIntent, ...]) -> None:
        self.intents = intents

    async def handle(self, *args: Any, **kwargs: Any) -> ReducerResult:
        return ReducerResult(
            intents=self.intents,
            merge_count=len(self.intents),
            fix_count=0,
            skip_count=0,
        )


class _ArmGate:
    def __init__(self, changes: dict[tuple[str, int], Change]) -> None:
        self._changes = changes

    async def handle(self, request: Any) -> EnumArmDecision:
        key = (request.candidate.repo, request.candidate.pr_number)
        if self._changes[key].withheld_by_arm_gate:
            return EnumArmDecision.WITHHOLD
        return EnumArmDecision.ARM


class _Fix:
    async def handle(self, command: Any) -> FixResult:
        return FixResult(prs_dispatched=0, prs_skipped=0)


class _Prune:
    def __init__(self, trace: Trace) -> None:
        self._trace = trace

    async def handle(self, command: Any) -> Any:
        self._trace.prunes.append((command.repo, command.pr_number))
        return SimpleNamespace(outcome="pruned")


class Bus:
    async def publish(self, *, topic: str, key: Any, value: bytes) -> None:
        return None


class World:
    """One invocation: one or several passes, each with its own changes."""

    def __init__(
        self,
        *passes: Sequence[Change],
        fail_read_calls: tuple[int, ...] = (),
        duplicate_intents: bool = False,
        inventory_total: int | None = None,
        merge: Any = None,
    ) -> None:
        self.passes = [list(p) for p in passes]
        self.changes: dict[tuple[str, int], Change] = {}
        self.trace = Trace()
        self.pass_index = 0
        self.duplicate_intents = duplicate_intents
        self.inventory_total = inventory_total
        self.explode_on_pass: int | None = None
        self.explosion: type[BaseException] = RuntimeError
        self.not_done_after_last = False
        self.merge_stand_in = merge or MergeStandIn(self.changes, self.trace)
        self.reader = ReadStandIn(self.changes, self.trace, fail_read_calls)

    def records(self) -> tuple[TriageRecord, ...]:
        return tuple(
            TriageRecord(
                pr_number=c.number,
                repo=c.repo,
                category=EnumPrCategory.GREEN,
                ticket_ids=("OMN-1",),
            )
            for c in self.current
        )

    @property
    def current(self) -> list[Change]:
        return self.passes[min(self.pass_index, len(self.passes)) - 1]

    def next_pass(self) -> InventoryResult:
        self.pass_index += 1
        if self.explode_on_pass == self.pass_index:
            raise self.explosion("invented failure in a later pass")
        self.changes.clear()
        self.changes.update({c.key: c for c in self.current})
        prs = tuple(
            PrRecord(
                pr_number=c.number,
                repo=c.repo,
                title="invented change",
                branch=f"feature-{c.number}",
                base_ref=c.base_ref,
                checks_status="success",
                is_draft=False,
            )
            for c in self.current
        )
        total = len(prs) if self.inventory_total is None else self.inventory_total
        return InventoryResult(prs=prs, total_collected=total)

    def census(self) -> Any:
        done = self.pass_index >= len(self.passes) and not self.not_done_after_last
        remainder = SimpleNamespace(repo=REPO, pr_number=999, title="", url="")
        return SimpleNamespace(
            sweep_done=done,
            open_count=0 if done else 1,
            remainders=() if done else (remainder,),
            query_failed=False,
        )

    def build(
        self, cls: type | None = None, event_bus: Any = None, **kwargs: Any
    ) -> Any:
        world = self
        base: Any = cls or RealOrchestrator

        class _WorldOrchestrator(base):
            async def _call_inventory(self, **call: Any) -> InventoryResult:
                result = world.next_pass()
                self._triage.records = world.records()
                intents = tuple(
                    ReducerIntent(
                        pr_number=c.number,
                        repo=c.repo,
                        intent=EnumReducerIntent.MERGE,
                    )
                    for c in world.current
                )
                if world.duplicate_intents:
                    intents = intents + intents
                    self._triage.records = world.records()
                self._reducer.intents = intents
                return result

            def _collect_org_wide_open_prs(self) -> Any:
                return world.census()

        deps: dict[str, Any] = {
            "inventory": SimpleNamespace(handle=lambda _: None),
            "triage": _Triage(()),
            "reducer": _Reducer(()),
            "arm_gate": _ArmGate(self.changes),
            "merge": self.merge_stand_in,
            "fix": _Fix(),
            "prune": _Prune(self.trace),
            "event_bus": event_bus or Bus(),
        }
        parameters = inspect.signature(RealOrchestrator.__init__).parameters
        if "container" in parameters and "container" not in kwargs:
            plugin = importlib.import_module(
                "omnimarket.nodes.node_pr_lifecycle_orchestrator.plugin"
            )
            container = importlib.import_module(
                "omnibase_core.models.container.model_onex_container"
            ).ModelONEXContainer()
            importlib.import_module(
                "omnibase_core.utils.util_run_coro_sync"
            ).run_coro_sync(
                plugin.register_pr_sweep_providers(container, merged_reader=self.reader)
            )
            deps["container"] = container
        deps.update(kwargs)
        return _WorldOrchestrator(**deps)

    def command(self, **overrides: Any) -> Any:
        values: dict[str, Any] = {
            "correlation_id": uuid4(),
            "run_id": f"round-{uuid4().hex[:12]}",
            "merge_only": True,
            "merge_wave_cap": 1000,
            "max_sweep_passes": max(len(self.passes), 1),
            "sweep_sleep_seconds": 0,
        }
        values.update(overrides)
        return StartCommand(**values)

    async def run(self, **overrides: Any) -> Round:
        orchestrator = self.build()
        command = self.command(**overrides)
        result = await orchestrator.handle(command)
        return Round(self, orchestrator, command, result)


@dataclass
class Round:
    world: World
    orchestrator: Any
    command: Any
    result: Any

    def concluded(self) -> set[tuple[str, int]]:
        return ledger_merged(self.orchestrator, self.command.run_id)

    def cleaned(self) -> list[tuple[str, int]]:
        return list(self.world.trace.prunes)

    def not_confirmed(self) -> set[tuple[str, int]]:
        refs = getattr(self.result, "prs_not_confirmed", None)
        assert refs is not None, "the result names no unconfirmed changes"
        return {(r.repo, r.pr_number) for r in refs}

    def result_file(self, state_dir: Path) -> dict[str, Any]:
        return result_file(state_dir, self.command.run_id)


def ledger_merged(orchestrator: Any, run_id: str) -> set[tuple[str, int]]:
    return {
        (e.repo, e.pr_number)
        for e in orchestrator.ledger(run_id).entries
        if e.conclusion == EnumPrLedgerConclusion.MERGED
    }


def result_file(state_dir: Path, run_id: str) -> dict[str, Any]:
    path = state_dir / "merge-sweep" / run_id / "result.json"
    loaded: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return loaded


def refs_in(payload: dict[str, Any]) -> set[tuple[str, int]]:
    assert "prs_not_confirmed" in payload, "no unconfirmed changes in the payload"
    return {(r["repo"], r["pr_number"]) for r in payload["prs_not_confirmed"]}


def assert_round(round_: Round, confirmed: set[tuple[str, int]]) -> None:
    """Ledger, clean-up, count and result all say the same confirmed changes."""
    concluded = round_.concluded()
    assert concluded == confirmed, (
        f"ledger concludes MERGED for {sorted(concluded)}, "
        f"confirmed are {sorted(confirmed)}"
    )
    cleaned = sorted(round_.cleaned())
    assert cleaned == sorted(confirmed), (
        f"clean-up was offered {cleaned}, confirmed are {sorted(confirmed)}"
    )
    counted = round_.result.prs_merged
    assert counted == len(confirmed), (
        f"result counts {counted} merged, confirmed are {len(confirmed)}"
    )


__all__ = [
    "MERGED_AT",
    "OTHER_REPO",
    "REPO",
    "TARGET",
    "Change",
    "ReadStandIn",
    "Round",
    "World",
    "assert_round",
    "ledger_merged",
    "orchestrator_module",
    "read_batch_size",
    "refs_in",
    "result_file",
]
