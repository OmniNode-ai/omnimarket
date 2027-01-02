# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Stand-ins for a change made after the may-be-sent mark (OMN-28609).

The writing part is driven through ``handle``. A case names a point after the
mark and what happens there. A request is counted where it enters the transport
stand-in, never from the handler's own list of sent requests. The handler's
clock is moved by the case.
"""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from omnimarket.events.pr_arm_gate import EnumArmActionMode
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubOperation,
    ModelPrLandingGithubFailed,
)
from omnimarket.nodes.node_pr_landing_github_effect.models.model_github_quota_reading import (
    ModelGithubQuotaReading,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import mutation_gate
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)

from . import test_pr_landing_window_road_omn_28609 as road
from .test_pr_landing_window_road_omn_28609 import (
    HEAD,
    REPO,
    ROW_KEY,
    TIP,
    MemoryStore,
    World,
    command,
    document,
    open_window,
    row,
)

#: Words that name no fact.
GENERAL = frozenset({"gate_refused", "admission_changed", "admission_unread"})
#: What the writing part may answer with when it sent nothing.
WITHHELD = frozenset({"window_refused", "gate_withheld"})
UNREAD = WITHHELD | {"transport_error"}
UNDER_QUOTA = WITHHELD | {"quota_floor"}

FAR = timedelta(days=10)


class Lab(World):
    """The road's world, with a clock and a hook at each read after the mark."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **over: Any) -> None:
        store = over.pop("store", None) or MemoryStore()
        self.base = road.JUDGED_AT.timestamp() + 1
        self.offset = 0.0
        self.pinned: float | None = None
        self.built: Any = None
        over.setdefault("setting", self.grant_for(timedelta(hours=1)))
        super().__init__(store, **over)
        open_window(store)
        self.marked = False
        self.merged_entries = 0
        self.hooks: dict[str, Callable[[], Any]] = {}
        self.headers: Callable[[str, dict[str, str]], dict[str, str]] | None = None
        self.config_change: Callable[[Any], Any] | None = None
        self.facts_change: dict[str, object] = {}
        self.facts_error = False
        self.landing_error = False
        self.pending_error = False
        self.goal_gone = False
        self.goal_replaced = False
        self.read_errors: set[str] = set()
        self.node_id: str | None = None
        self.base_ref = "dev"
        self._watch_store()
        self._watch_config(monkeypatch)

    # --- the clock and the grant ---

    def now(self) -> float:
        return self.base + self.offset if self.pinned is None else self.pinned

    def at(self) -> datetime:
        return datetime.fromtimestamp(self.now(), UTC)

    def grant_for(self, lifetime: timedelta, **over: Any) -> Any:
        whole = int(road.JUDGED_AT.timestamp()) + 1
        expires = datetime.fromtimestamp(whole, UTC) + lifetime
        return document(expires_at=expires, **over)

    def advance(self, seconds: float) -> None:
        self.offset += seconds

    # --- the points ---

    async def point(self, name: str) -> None:
        if not self.marked:
            return
        hook = self.hooks.pop(name, None)
        if hook is None:
            return
        done = hook()
        if inspect.isawaitable(done):
            await done

    def _watch_store(self) -> None:
        store = self.store
        guarded = store.compare_and_set_guarded
        load = store.load

        def mark(*args: Any, **kwargs: Any) -> bool:
            landed = guarded(*args, **kwargs)
            if landed:
                self.marked = True
                hook = self.hooks.pop("mark", None)
                if hook is not None:
                    hook()
            return landed

        def loaded(key: str) -> Any:
            stored = load(key)
            if self.marked and key == ROW_KEY:
                # The end of the first read of the window row after the mark.
                hook = self.hooks.pop("final_load", None)
                if hook is not None:
                    hook()
            return stored

        store.compare_and_set_guarded = mark
        store.load = loaded

    def _watch_config(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def config() -> Any:
            current = load_contract_config()
            if self.marked and self.config_change is not None:
                return self.config_change(current)
            return current

        for module in (handler_module, mutation_gate):
            monkeypatch.setattr(module, "load_contract_config", config)

    # --- the source host ---

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        text = json.dumps(request.body)
        if "mergePullRequest(" in text:
            kind = "merge"
        elif "mergeStateStatus" in text:
            kind = "pull"
        elif "/branches/" in request.path:
            kind = "branch"
        else:
            kind = "read_back"
        if kind == "merge":
            self.merged_entries += 1
        await self.point(kind)
        if self.marked and kind in self.read_errors:
            self.sent.append(request)
            raise OSError("no answer")
        response = await super().send(request)
        headers = dict(response.headers)
        if kind != "pull":
            headers["x-ratelimit-resource"] = "graphql" if kind == "merge" else "core"
        if self.headers is not None and self.marked:
            headers = self.headers(kind, headers)
        return response.model_copy(update={"headers": headers})

    def _repository(self) -> dict[str, Any]:
        repository = super()._repository()
        pull = repository["pullRequest"]
        pull["baseRefName"] = self.base_ref
        if self.node_id is not None:
            pull["id"] = self.node_id
        return repository

    # --- the projections and the workflow row ---

    def facts(self, config: object) -> Any:
        inner = super().facts(config)
        lab = self

        class Reader:
            async def read(self, *args: Any) -> Any:
                # The source is as fresh as the moment the read began.
                begun = lab.at()
                await lab.point("facts")
                if lab.marked and lab.facts_error:
                    raise OSError("the projection does not answer")
                facts = await inner.read(*args)
                update: dict[str, object] = {
                    "ledger_newest_projected_at": begun - timedelta(seconds=1)
                }
                if lab.marked:
                    update.update(lab.facts_change)
                return facts.model_copy(update=update)

        return Reader()

    async def load_landing(self, key: str) -> tuple[str, int]:
        if self.marked and self.landing_error:
            raise OSError("the row store does not answer")
        await self.point("landing_row")
        payload, _ = await super().load_landing(key)
        if self.goal_gone and self.marked:
            stored = ModelPrLandingWorkflowRow.model_validate_json(payload)
            payload = stored.model_copy(update={"goal": None}).model_dump_json()
        if self.goal_replaced and self.marked:
            stored = ModelPrLandingWorkflowRow.model_validate_json(payload)
            assert stored.goal is not None
            newer = stored.goal.observed_at + timedelta(seconds=1)
            goal = stored.goal.model_copy(update={"observed_at": newer})
            payload = stored.model_copy(update={"goal": goal}).model_dump_json()
        version = self.store.workflow_version
        await self.point("after_landing_row")
        return payload, version

    async def command_pending(self, command_: Any, *args: object) -> Any:
        await self.point("pending")
        if self.marked and self.pending_error:
            raise OSError("the pending check does not answer")
        answer = await super().command_pending(command_, *args)
        read_again = answer.read_again
        if read_again is None:
            return answer

        async def again() -> Any:
            second = await read_again()
            await self.point("after_last_pending")
            return second

        return dataclasses.replace(answer, read_again=again)

    def handler(self) -> Any:
        return handler_module.HandlerPrLandingGithubEffect(
            self,
            clock=self.now,
            gate_facts_factory=self.facts,
            command_pending=self.command_pending,
            window_setting=self.read_setting,
            window_store=lambda _setting: self.store,
            load_landing=self.load_landing,
        )

    def writing_part(self) -> Any:
        """One handler for the case, so that a case can reach its quota readings."""
        if self.built is None:
            self.built = self.handler()
        return self.built

    async def run(self) -> Any:
        return await self.writing_part().handle(command())


# --- what the config says after the mark --------------------------------------


def kill_switch(config: Any) -> Any:
    policy = config.arm_policy.model_copy(update={"kill_switch": True})
    return dataclasses.replace(config, arm_policy=policy)


def arm_action_off(config: Any) -> Any:
    policy = config.arm_policy.model_copy(
        update={"action_mode": EnumArmActionMode.REPORT_ONLY}
    )
    return dataclasses.replace(config, arm_policy=policy)


def arm_dry_run(config: Any) -> Any:
    operations = config.dry_run_operations | {
        EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    }
    return dataclasses.replace(config, dry_run_operations=operations)


def reading(identity: str, remaining: int) -> ModelGithubQuotaReading:
    return ModelGithubQuotaReading(
        identity=identity,
        resource="graphql",
        limit=5000,
        remaining=remaining,
        used=5000 - remaining,
        reset=4_000_000_000,
    )


# --- the judgment of one case -------------------------------------------------


def assert_nothing_entered(world: Lab) -> None:
    assert world.merged_entries == 0, "a merge request entered the transport"


def assert_named(reason: str | None, names: tuple[str, ...]) -> None:
    assert reason, "the stored row names no reason"
    assert reason not in GENERAL, f"the stored reason names no fact: {reason}"
    if names:
        assert any(name in reason for name in names), (
            f"the stored reason {reason!r} names none of {names}"
        )


def assert_withheld(
    world: Lab,
    result: Any,
    names: tuple[str, ...],
    returned: frozenset[str] = WITHHELD,
) -> None:
    assert_nothing_entered(world)
    stored = row(world.store)
    assert stored.state.value == "unsent", stored
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.reason.value in returned, result
    assert_named(stored.reason, names)


def take_over(world: Lab) -> None:
    """A second execution recovers the marked row."""
    taken = row(world.store).model_copy(
        update={"state": "uncertain", "execution_id": "recovery"}
    )
    world.store.put(ROW_KEY, taken.model_dump_json())


def assert_winners_row(world: Lab) -> None:
    stored = row(world.store)
    assert (stored.state.value, stored.execution_id) == ("uncertain", "recovery")


async def cancel_at(world: Lab, point: str, before: Callable[[], None] | None) -> None:
    """Cancel the running command while it waits in the read named ``point``."""
    reached = asyncio.Event()

    async def wait_here() -> None:
        if before is not None:
            before()
        reached.set()
        await asyncio.Event().wait()

    world.hooks[point] = wait_here
    running = asyncio.ensure_future(world.run())
    waiting = asyncio.ensure_future(reached.wait())
    await asyncio.wait({running, waiting}, return_when=asyncio.FIRST_COMPLETED)
    if not reached.is_set():
        waiting.cancel()
        await running
        raise AssertionError(
            f"no {point} read after the mark; merge entries: {world.merged_entries}"
        )
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running


__all__ = [
    "FAR",
    "HEAD",
    "REPO",
    "TIP",
    "UNDER_QUOTA",
    "UNREAD",
    "WITHHELD",
    "Lab",
    "arm_action_off",
    "arm_dry_run",
    "assert_named",
    "assert_nothing_entered",
    "assert_winners_row",
    "assert_withheld",
    "cancel_at",
    "kill_switch",
    "reading",
    "take_over",
]
