# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The four entries of the pull request sweep's start command, with recording arms.

The orchestrator is the real one. Inventory, triage, reducer, arm gate, merge,
the read after a round, repair, verification, clean-up and stall remedy are
stand-ins that write down every change they were asked about. The entries are the
command model, the standalone reader, the module entry and the handler itself.
No network, no GitHub and no broker.
"""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.events.pr_arm_gate import EnumArmDecision
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_result import (
    ModelPrMergeResult,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator import __main__ as module_entry
from omnimarket.nodes.node_pr_lifecycle_orchestrator import consumer, plugin
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers import (
    handler_pr_lifecycle_orchestrator as orchestrator_module,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.protocols.protocol_sub_handlers import (
    EnumPrCategory,
    EnumReducerIntent,
    FixResult,
    InventoryResult,
    PrTriageResult,
    ReducerIntent,
    ReducerResult,
    TriageRecord,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrNodeState,
)

StartCommand = orchestrator_module.ModelPrLifecycleStartCommand
_RealOrchestrator = orchestrator_module.HandlerPrLifecycleOrchestrator

REPO = "acme-test/widget"
OTHER_REPO = "acme-test/gadget"
# Every change that is open in either repository: more than any case names.
OPEN_NUMBERS = (7, 8, 9, 10)
EVENT_TYPE = "omnimarket.pr-lifecycle-orchestrator-start"


class Arms:
    """What each arm of the sweep was asked."""

    def __init__(self, *, not_done: bool = False) -> None:
        self.not_done = not_done
        self.commands: list[Any] = []
        self.inventory: list[tuple[str, tuple[int, ...]]] = []
        self.merge: list[tuple[str, int]] = []
        self.fix: list[tuple[str, int]] = []
        self.verify: list[tuple[str, int]] = []
        self.prune: list[tuple[str, int]] = []
        self.stall: list[tuple[str, int]] = []
        self.enumerated: list[str] = []

    def touched(self) -> set[tuple[str, int]]:
        return set(self.merge + self.fix + self.verify + self.prune + self.stall)


class _Inventory:
    """The inventory handler's own input, so the real fan-out adapter runs."""

    def __init__(self, arms: Arms) -> None:
        self._arms = arms

    def handle(self, request: Any) -> Any:
        numbers = tuple(request.pr_numbers)
        self._arms.inventory.append((request.repo, numbers))
        states = tuple(
            SimpleNamespace(
                pr_number=number,
                repo=request.repo,
                title="invented change",
                head_ref=f"feature-{number}",
                base_ref="trunk",
                head_sha=f"head-{number}",
                is_draft=False,
            )
            for number in numbers
        )
        stuck = [
            SimpleNamespace(
                repo=request.repo,
                pr_number=number,
                queue_state="AWAITING_CHECKS",
                merge_group_run_count=0,
                head_sha=f"head-{number}",
            )
            for number in numbers
        ]
        return SimpleNamespace(pr_states=states, stuck_queue_prs=stuck)


def _category(number: int) -> EnumPrCategory:
    return EnumPrCategory.GREEN if number % 2 else EnumPrCategory.RED


class _Triage:
    async def handle(self, request: Any) -> PrTriageResult:
        prs = getattr(request, "prs", request)
        records = tuple(
            TriageRecord(
                pr_number=pr.pr_number,
                repo=pr.repo,
                category=_category(pr.pr_number),
                ticket_ids=("OMN-1",),
            )
            for pr in prs
        )
        return PrTriageResult(
            classified=records,
            green_count=sum(r.category == EnumPrCategory.GREEN for r in records),
            non_green_count=sum(r.category != EnumPrCategory.GREEN for r in records),
        )


class _Reducer:
    async def handle(self, *args: Any, **kwargs: Any) -> ReducerResult:
        classified = kwargs.get("classified") or args[0]
        classified = getattr(classified, "classified", classified)
        intents = tuple(
            ReducerIntent(
                pr_number=r.pr_number,
                repo=r.repo,
                intent=EnumReducerIntent.MERGE
                if r.category == EnumPrCategory.GREEN
                else EnumReducerIntent.FIX,
            )
            for r in classified
        )
        return ReducerResult(
            intents=intents,
            merge_count=sum(i.intent == EnumReducerIntent.MERGE for i in intents),
            fix_count=sum(i.intent == EnumReducerIntent.FIX for i in intents),
            skip_count=0,
        )


class _ArmGate:
    async def handle(self, request: Any) -> EnumArmDecision:
        return EnumArmDecision.ARM


class _Evidence:
    """The read of a change's own checks before arming: every one passes."""

    async def verify_fix_landed(
        self, repo: str, pr_number: int, ticket_id: str | None = None
    ) -> Any:
        return SimpleNamespace(verified=True, reason="")


class _Merge:
    def __init__(self, arms: Arms) -> None:
        self._arms = arms

    async def handle(self, command: Any) -> Any:
        self._arms.merge.append((command.repo, command.pr_number))
        return ModelPrMergeResult(
            action="enqueued",
            node_id=f"{command.repo} {command.pr_number}",
            correlation_id=command.correlation_id,
            pr_number=command.pr_number,
            repo=command.repo,
            merge_action="invented",
            error=None,
            completed_at=datetime.now(tz=UTC),
        )


class _Fix:
    def __init__(self, arms: Arms) -> None:
        self._arms = arms

    async def handle(self, command: Any) -> FixResult:
        self._arms.fix.append((command.repo, command.pr_number))
        return FixResult(prs_dispatched=1, prs_skipped=0)


class _Prune:
    def __init__(self, arms: Arms) -> None:
        self._arms = arms

    async def handle(self, command: Any) -> Any:
        self._arms.prune.append((command.repo, command.pr_number))
        return SimpleNamespace(outcome="pruned")


class _MergedReader:
    """Every change the merge stand-in was asked about reads as merged."""

    def read_states(self, node_ids: Any) -> dict[str, Any]:
        states = {}
        for node_id in node_ids:
            repo, number = node_id.split(" ")
            states[node_id] = ModelPrNodeState(
                node_id=node_id,
                state="MERGED",
                merged_at="2030-01-02T03:04:05Z",
                closed_at=None,
                repository=repo,
                pr_number=int(number),
                base_ref_name="trunk",
            )
        return states


class _Bus:
    async def publish(self, *, topic: str, key: Any, value: bytes) -> None:
        return None


def recording_orchestrator(arms: Arms) -> type:
    """A drop-in for the handler class: the real one over recording stand-ins."""

    class _Recording(_RealOrchestrator):
        def __init__(self, **kwargs: Any) -> None:
            container = ModelONEXContainer()
            run_coro_sync(
                plugin.register_pr_sweep_providers(
                    container, merged_reader=_MergedReader()
                )
            )
            super().__init__(
                inventory=_Inventory(arms),
                triage=_Triage(),
                reducer=_Reducer(),
                arm_gate=_ArmGate(),
                pr_evidence_readback=_Evidence(),
                merge=_Merge(arms),
                fix=_Fix(arms),
                prune=_Prune(arms),
                event_bus=kwargs.get("event_bus") or _Bus(),
                container=container,
            )

        async def handle(self, command: Any) -> Any:
            arms.commands.append(command)
            if arms.not_done:
                # A reader that lost the one-pass choice fails here instead of
                # standing for its declared passes and pauses.
                command = command.model_copy(
                    update={"sweep_sleep_seconds": 0, "max_sweep_passes": 3}
                )
            return await super().handle(command)

        def _enumerate_open_pr_numbers(self, repo: str) -> tuple[int, ...]:
            arms.enumerated.append(repo)
            return OPEN_NUMBERS

        def _enumerate_repos(self) -> tuple[str, ...]:
            arms.enumerated.append("*")
            return (REPO, OTHER_REPO)

        def _collect_org_wide_open_prs(self) -> Any:
            remainder = SimpleNamespace(repo=REPO, pr_number=999, title="", url="")
            return SimpleNamespace(
                sweep_done=not arms.not_done,
                open_count=1 if arms.not_done else 0,
                remainders=(remainder,) if arms.not_done else (),
                query_failed=False,
            )

        def _verification_target_for(self, repo: str, pr_number: int) -> Any:
            arms.verify.append((repo, pr_number))
            return orchestrator_module.EnumVerificationTarget.SKIPPED_NO_MAPPING

        def _make_merge_queue_adapter(self) -> Any:
            async def remediate(repo: str, pr_number: int) -> str:
                arms.stall.append((repo, pr_number))
                return "requeued"

            return SimpleNamespace(remediate_queue_stall=remediate)

    return _Recording


def use_recording(monkeypatch: pytest.MonkeyPatch, *, not_done: bool = False) -> Arms:
    """Put the recording orchestrator where every entry looks for the handler."""
    arms = Arms(not_done=not_done)
    recording = recording_orchestrator(arms)
    monkeypatch.setattr(
        orchestrator_module, "HandlerPrLifecycleOrchestrator", recording
    )
    monkeypatch.setattr(module_entry, "HandlerPrLifecycleOrchestrator", recording)
    return arms


def run_handler(monkeypatch: pytest.MonkeyPatch, command: Any, **kwargs: Any) -> Arms:
    arms = use_recording(monkeypatch, **kwargs)
    handler = orchestrator_module.HandlerPrLifecycleOrchestrator()
    asyncio.run(handler.handle(command))
    return arms


class _FakeConsumer:
    messages: list[bytes] = []

    def __init__(self, *topics: str, **kwargs: Any) -> None:
        self._decode = kwargs.get("value_deserializer")

    async def start(self) -> None:
        return None

    stop = commit = start

    async def __aiter__(self) -> Any:
        for raw in type(self).messages:
            value = self._decode(raw) if self._decode else raw
            yield SimpleNamespace(value=value)


class _FakeProducer:
    sent: list[tuple[str, dict[str, Any]]] = []

    def __init__(self, **kwargs: Any) -> None:
        self._encode = kwargs["value_serializer"]

    async def start(self) -> None:
        return None

    stop = start

    async def send_and_wait(self, topic: str, value: Any) -> None:
        type(self).sent.append((topic, json.loads(self._encode(value))))


def run_consumer(
    monkeypatch: pytest.MonkeyPatch, *messages: bytes | dict[str, Any], **kwargs: Any
) -> tuple[Arms, list[dict[str, Any]], list[dict[str, Any]]]:
    """Feed raw messages to the standalone reader: arms, completed, failed."""
    import aiokafka

    arms = use_recording(monkeypatch, **kwargs)
    _FakeConsumer.messages = [
        m if isinstance(m, bytes) else json.dumps(m).encode() for m in messages
    ]
    _FakeProducer.sent = []
    monkeypatch.setattr(aiokafka, "AIOKafkaConsumer", _FakeConsumer)
    monkeypatch.setattr(aiokafka, "AIOKafkaProducer", _FakeProducer)
    monkeypatch.setattr(consumer, "build_aiokafka_auth_kwargs_from_env", dict)
    monkeypatch.setattr(consumer.signal, "signal", lambda *_: None)
    asyncio.run(consumer._run_consumer("unused", "unused"))
    completed = [v for t, v in _FakeProducer.sent if "completed" in t]
    failed = [v for t, v in _FakeProducer.sent if "failed" in t]
    return arms, completed, failed


def run_module(
    monkeypatch: pytest.MonkeyPatch, input_json: str, **kwargs: Any
) -> tuple[Arms, int]:
    """Run the module entry on one --input value: arms and exit code."""
    arms = use_recording(monkeypatch, **kwargs)
    monkeypatch.setattr(sys, "argv", ["prog", "--input", input_json])
    try:
        module_entry.main()
    except SystemExit as exc:
        return arms, int(exc.code or 0)
    return arms, 0


def payload(**fields: Any) -> dict[str, Any]:
    return {"correlation_id": str(uuid4()), "run_id": "start-case", **fields}


def envelope(body: dict[str, Any], **outer: Any) -> dict[str, Any]:
    values: dict[str, Any] = {"event_type": EVENT_TYPE, "payload": body}
    if "correlation_id" in body:
        values["correlation_id"] = body["correlation_id"]
    values.update(outer)
    return values


def every_arm(**fields: Any) -> dict[str, Any]:
    """A payload that lets each arm of the sweep act."""
    return payload(
        verify=True,
        action_mode="enforce",
        merge_queue_mutation_kill_switch=False,
        enable_stall_remediation=True,
        merge_wave_cap=1000,
        loop_until_done=False,
        **fields,
    )


def named(repo: str, *numbers: int) -> set[tuple[str, int]]:
    return {(repo, number) for number in numbers}


__all__ = [
    "EVENT_TYPE",
    "OPEN_NUMBERS",
    "OTHER_REPO",
    "REPO",
    "Arms",
    "InventoryResult",
    "StartCommand",
    "envelope",
    "every_arm",
    "named",
    "payload",
    "run_consumer",
    "run_handler",
    "run_module",
    "use_recording",
]
