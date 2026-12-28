# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The orchestrator half of the one-target window (OMN-28609).

The real orchestrator runs each message as the runtime does: the row is bound on
the ``state_io`` seam, the contract's codec flushes what the leg wrote, and a
fresh handler takes the next message. Its command goes to the real writing part
against a recording source host, and the writing part's serialized answer goes
back through the orchestrator's ingress.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import BaseModel, ValidationError

from omnimarket.events.pr_landing.model_pr_landing_observation import landing_key
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_admission import (
    ModelPrLandingWindowAdmission,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    HandlerPrLandingGithubEffect,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelGithubPrStateFact,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers.handler_pr_landing_orchestrator import (
    HandlerPrLandingOrchestrator,
    window_dispatch_id,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingAutobindPrompt,
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingGithubFailedIngress,
    ModelPrLandingGoalJudgedIngress,
    ModelPrLandingMergedIngress,
    ModelPrLandingReconcileCommand,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    HandlerPrLandingGoalBinding,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)
from omnimarket.nodes.node_pr_landing_orchestrator.state_codec import StateIoCodec

from ._builders import (
    ArmingGate,
    FixedClassifier,
    answer,
    check_run,
    passing_gate_facts,
    requests_in,
)

REPO = "OmniNode-ai/omnimarket"
PR = 7
KEY = landing_key(REPO, PR)
HEAD = "a" * 40
TIP = "b" * 40
COMMIT = "c" * 40
NODE = "PR_7"
TICKET = "OMN-19829"
ROW_KEY = f"landing_window|row|{REPO}"
ON = ModelPrLandingWindowSetting(active=True, store_connect_timeout_seconds=5)
OFF = ModelPrLandingWindowSetting(active=False, store_connect_timeout_seconds=5)
DISPATCH = window_dispatch_id(KEY, 1, HEAD)


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


class _BindingOn:
    """A settings store that turns the goal binding on."""

    async def read_current(self, overlay_id: str) -> dict[str, object]:
        return {"document": {"write_goal_binding": True}}


class Crash(BaseException):
    """The process dies: nothing may handle it."""


class Stored(BaseModel):
    payload: str | None
    version: int


class WindowStore:
    """The window's rows; the guard reads the workflow row the runtime holds."""

    def __init__(self, workflow_version: Callable[[], int]) -> None:
        self.rows: dict[str, tuple[str, int]] = {}
        self.workflow_version = workflow_version

    def load(self, key: str) -> Stored:
        payload, version = self.rows.get(key, (None, 0))
        return Stored(payload=payload, version=version)

    def load_prefix(self, prefix: str) -> tuple[str, ...]:
        return tuple(self.rows[k][0] for k in sorted(self.rows) if k.startswith(prefix))

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        if self.rows.get(key, (None, 0))[1] != expected_version:
            return False
        self.rows[key] = (payload, new_version)
        return True

    def first_act(
        self,
        record_key: str,
        won_payload: str,
        lost_payload: str,
        key: str,
        expected_version: int,
        payload: str | None,
    ) -> str:
        if record_key in self.rows:
            return "duplicate"
        won = (
            payload is not None and self.rows.get(key, (None, 0))[1] == expected_version
        )
        if won:
            self.rows[key] = (payload or "", expected_version + 1)
        self.rows[record_key] = (won_payload if won else lost_payload, 1)
        return "won" if won else "lost"

    def compare_and_set_guarded(
        self,
        key: str,
        expected_version: int,
        payload: str,
        *,
        guard_table: str,
        guard_key_column: str,
        guard_key: str,
        guard_version: int,
    ) -> bool:
        if self.workflow_version() != guard_version:
            return False
        return self.compare_and_set(
            key, expected_version, expected_version + 1, payload
        )

    def put(self, key: str, payload: str) -> None:
        self.rows[key] = (payload, self.rows.get(key, (None, 0))[1] + 1)


def now() -> datetime:
    return datetime.now(UTC)


class World:
    """The runtime's row, the window store, the source host and the settings."""

    def __init__(self, *, setting: ModelPrLandingWindowSetting | None = ON) -> None:
        self.state: dict[str, tuple[str, int]] = {}
        self.store = WindowStore(lambda: self.state.get(KEY, ("", 0))[1])
        self.setting: ModelPrLandingWindowSetting | None = setting
        self.setting_error = False
        self.tip = TIP
        self.answer = "merged"
        self.sent: list[ModelGithubHttpRequest] = []
        self.on_facts: Callable[[], None] | None = None
        self.effect_setting_error = False
        # 1 is the first admission read; 2 comes after the last read of the row.
        self.on_facts_at = 1
        self.facts_reads = 0
        self.companion_needed = False
        self.disarm_enforced = False
        self.quota_left = 4000

    # --- the runtime ---

    def read_setting(self) -> ModelPrLandingWindowSetting | None:
        if self.setting_error:
            raise ValueError("the settings store does not answer")
        return self.setting

    def orchestrator(self) -> HandlerPrLandingOrchestrator:
        config = load_contract_config()
        if self.companion_needed:
            config = dataclasses.replace(config, companion_exempt_repos=frozenset())
        if self.disarm_enforced:
            config = dataclasses.replace(config, dry_run_operations=frozenset())
        return HandlerPrLandingOrchestrator(
            config=config,
            classifier=FixedClassifier(),
            arm_gate=ArmingGate(),
            gate_facts=passing_gate_facts(),
            window_setting=self.read_setting,
            window_store=lambda _setting: self.store,
            # The command carries the judgment that authorised this dispatch.
            goal_binding_switch=HandlerPrLandingGoalBinding(
                store=_BindingOn(), environ={}
            ),
        )

    async def deliver(self, message: Any) -> list[BaseModel]:
        """One leg as the runtime runs it: bind the row, handle, flush, persist."""
        payload, version = self.state.get(KEY, (None, 0))
        token = CONTEXTVAR_STATE_IO_ROWS.set({KEY: (payload, version)})
        try:
            emitted = await self.orchestrator().handle(message)
            written = StateIoCodec().flush(KEY)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(token)
        if written is not None:
            self.state[KEY] = (written, version + 1)
        return emitted

    def row(self) -> ModelPrLandingWorkflowRow:
        return decode_row(self.state[KEY][0])

    def clear_outbox(self) -> None:
        """The runtime publishes the row's pending emissions: a write, no new fact."""
        payload, version = self.state[KEY]
        self.state[KEY] = (payload, version + 1)

    def recover_stale(self) -> None:
        """The runtime gives up on the flight, as its recovery sweep writes it."""
        payload, version = self.state[KEY]
        stored = json.loads(payload)
        stored["failure_reason"] = "stale_in_flight_recovery"
        stored["in_flight"] = False
        self.state[KEY] = (json.dumps(stored), version + 1)

    # --- the source host ---

    @property
    def merges(self) -> list[ModelGithubHttpRequest]:
        return [r for r in self.sent if "mergePullRequest(" in json.dumps(r.body)]

    @property
    def writes(self) -> list[ModelGithubHttpRequest]:
        return [
            r
            for r in self.sent
            if r.method != "GET" and "mergeStateStatus" not in json.dumps(r.body)
        ]

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        text = json.dumps(request.body)
        body: dict[str, Any] = {}
        if "mergePullRequest(" in text:
            if self.answer == "crash":
                raise Crash
            if self.answer == "lost":
                raise OSError("no answer")
            body = {
                "data": {
                    "mergePullRequest": {
                        "pullRequest": {
                            "number": PR,
                            "merged": True,
                            "mergeCommit": {"oid": COMMIT},
                        }
                    }
                }
            }
        elif "mergeStateStatus" in text:
            body = {"data": {"repository": self._repository()}}
        elif "/branches/" in request.path:
            body = {"commit": {"sha": self.tip}}
        return ModelGithubHttpResponse(
            status=200,
            headers={
                "x-ratelimit-limit": "5000",
                "x-ratelimit-remaining": str(self.quota_left),
                "x-ratelimit-used": "1000",
                "x-ratelimit-reset": "4000000000",
                "x-ratelimit-resource": "graphql",
            },
            body=body,
        )

    def _repository(self) -> dict[str, Any]:
        return {
            "autoMergeAllowed": True,
            "pullRequest": {
                "id": NODE,
                "number": PR,
                "headRefOid": HEAD,
                "baseRefName": "dev",
                "baseRefOid": self.tip,
                "isDraft": False,
                "title": f"feat({TICKET}): a change",
                "labels": {"nodes": []},
                "state": "OPEN",
                "merged": False,
                "autoMergeRequest": None,
                "isInMergeQueue": False,
                "isMergeQueueEnabled": False,
                "mergeStateStatus": "CLEAN",
            },
        }

    def effect(self) -> HandlerPrLandingGithubEffect:
        def setting() -> ModelPrLandingWindowSetting | None:
            if self.effect_setting_error:
                raise ValueError("the settings store does not answer")
            return self.read_setting()

        def facts(_config: object) -> Any:
            reader = passing_gate_facts()
            self.facts_reads += 1
            if self.on_facts is not None and self.facts_reads == self.on_facts_at:
                hook, self.on_facts = self.on_facts, None
                hook()
            return reader

        async def load_landing(key: str) -> tuple[str, int] | None:
            return self.state.get(key)

        return HandlerPrLandingGithubEffect(
            self,
            gate_facts_factory=facts,
            window_setting=setting,
            window_store=lambda _setting: self.store,
            load_landing=load_landing,
        )

    async def run_effect(
        self, command: ModelPrLandingGithubRequest
    ) -> ModelPrLandingGithubCompletedIngress | ModelPrLandingGithubFailedIngress:
        """The writing part's answer, serialized and read back at the ingress."""
        result = await self.effect().handle(command)
        wire = result.model_dump_json()
        if isinstance(result, ModelPrLandingGithubCompleted):
            return ModelPrLandingGithubCompletedIngress.model_validate_json(wire)
        return ModelPrLandingGithubFailedIngress.model_validate_json(wire)

    # --- a person's event ---

    def open_window(
        self,
        *,
        node: str = NODE,
        state: str = "open",
        row_window: int = 1,
        grants: int = 1,
        **over: object,
    ) -> None:
        at_issue = ModelPrLandingWindowAdmission(
            head_sha=HEAD,
            base_ref="dev",
            base_sha=TIP,
            dispatch_pending=True,
            goal_verdict="admitted",
            holds=(),
            kill_switch=False,
            mode="enforce",
            proof_head_sha=HEAD,
        )
        fields: dict[str, object] = {
            "window_number": 1,
            "repository": REPO,
            "pr_number": PR,
            "pr_node_id": NODE,
            "head_sha": HEAD,
            "base_ref": "dev",
            "base_sha": TIP,
            "ticket": TICKET,
            "dispatch_id": DISPATCH,
            "method": "SQUASH",
            "issued_at": now() - timedelta(minutes=1),
            "expires_at": now() + timedelta(hours=1),
            "issuer": "person",
            "admission": at_issue,
            "admission_digest": ModelPrLandingWindowGrant.digest_of(at_issue),
        }
        fields.update(over)
        for index in range(grants):
            grant = ModelPrLandingWindowGrant.model_validate(
                {**fields, "grant_id": f"g-{index}"}
            )
            self.store.put(
                f"landing_window|grant|{REPO}|{fields['window_number']}|g-{index}",
                grant.model_dump_json(),
            )
        self.store.put(
            ROW_KEY,
            ModelPrLandingWindowRow.model_validate(
                {
                    "window_number": row_window,
                    "state": state,
                    "repository": REPO,
                    "pr_node_id": node,
                }
            ).model_dump_json(),
        )

    def window_row(self) -> ModelPrLandingWindowRow:
        payload = self.store.load(ROW_KEY).payload
        assert payload is not None
        return ModelPrLandingWindowRow.model_validate_json(payload)


def prompt() -> ModelPrLandingAutobindPrompt:
    return ModelPrLandingAutobindPrompt.model_validate(
        {
            "block_reason": "receipt_evidence_source_autobind",
            "correlation_id": str(uuid4()),
            "pr_number": PR,
            "repo": REPO,
            "requested_at": now().isoformat(),
            "ticket_id": TICKET,
        }
    )


def reconcile() -> ModelPrLandingReconcileCommand:
    return ModelPrLandingReconcileCommand.model_validate(
        {"repository": REPO, "pr_number": PR, "requested_at": now(), "tick_id": "t"}
    )


def merged_event() -> ModelPrLandingMergedIngress:
    return ModelPrLandingMergedIngress.model_validate(
        {
            "event_id": "merged-1",
            "repo": REPO,
            "branch": "dev",
            "pr_number": PR,
            "ticket": TICKET,
            "merged_at": now().isoformat(),
        }
    )


def pr_fact(**over: object) -> ModelGithubPrStateFact:
    fact = {
        "pr_number": PR,
        "head_sha": HEAD,
        "base_ref": "dev",
        "base_sha": TIP,
        "mergeable_state": "clean",
        "state": "open",
        "merged": False,
        "draft": False,
        "title": f"feat({TICKET}): a change",
        "labels": (),
        "auto_merge_armed": False,
        "pr_node_id": NODE,
    }
    return ModelGithubPrStateFact.model_validate({**fact, **over})


async def to_the_arm(world: World) -> list[BaseModel]:
    """Prompt, read the PR, admit its goal, read its checks: what the arm leg emits."""
    emitted = await world.deliver(prompt())
    (read,) = requests_in(emitted)
    emitted = await world.deliver(answer(read, pr_state=pr_fact()))
    (checks,) = requests_in(emitted)
    await world.deliver(
        ModelPrLandingGoalJudgedIngress.model_validate(
            {
                "correlation_id": str(uuid4()),
                "repository": REPO,
                "pr_number": PR,
                "head_sha": HEAD,
                "verdict": "admitted",
                "observed_at": now(),
            }
        )
    )
    return await world.deliver(
        answer(checks, check_runs=(check_run("CI", 1, 1, head=HEAD),))
    )


async def next_pass(
    world: World, head: str = HEAD, minutes: int = 10
) -> list[BaseModel]:
    """A later reconcile tick, its reads answered, until the workflow is quiet."""
    later = ModelPrLandingReconcileCommand.model_validate(
        {
            "repository": REPO,
            "pr_number": PR,
            "requested_at": now() + timedelta(minutes=minutes),
            "tick_id": "later",
        }
    )
    emitted = await world.deliver(later)
    queue = requests_in(emitted)
    while queue:
        request = queue.pop(0)
        if request.operation.value == "read_pr_state":
            reply = answer(request, pr_state=pr_fact(head_sha=head))
        elif request.operation.value == "read_head_checks":
            reply = answer(request, check_runs=(check_run("CI", 1, 1, head=head),))
        elif request.operation.value == "disarm":
            reply = answer(request)
        else:
            continue
        more = await world.deliver(reply)
        emitted += more
        queue += requests_in(more)
    return emitted


def writes_of(emitted: list[BaseModel]) -> list[ModelPrLandingGithubRequest]:
    return [
        r for r in requests_in(emitted) if not r.operation.value.startswith("read_")
    ]


def reasons(emitted: list[BaseModel]) -> list[str]:
    return [reason for e in emitted if (reason := getattr(e, "withheld_reason", None))]


def kinds(emitted: list[BaseModel]) -> list[str]:
    return [type(e).__name__ for e in emitted]


def outcome(world: World) -> str | None:
    member = world.row().window
    assert member is not None
    return member.outcome


async def granted_command(world: World) -> ModelPrLandingGithubRequest:
    world.open_window()
    (command,) = writes_of(await to_the_arm(world))
    return command


# --- one grant, one command, one merge ----------------------------------------


async def test_dispatch_requires_one_exact_current_grant_and_merges_once() -> None:
    world = World()
    command = await granted_command(world)
    assert (command.operation.value, command.merge_method) == (
        "arm_auto_merge",
        "SQUASH",
    )
    assert (command.window_number, command.dispatch_id) == (1, DISPATCH)
    member = world.row().window
    assert member is not None
    assert member.outcome is None
    reply = await world.run_effect(command)
    done = await world.deliver(reply)
    assert len(world.merges) == 1
    assert len(world.writes) == 1
    assert kinds(done).count("ModelPrLandingMerged") == 1
    row = world.row()
    assert row.window is not None
    assert (row.window.outcome, row.window.merge_commit_sha) == ("merged", COMMIT)
    assert row.effect_in_flight is None
    assert row.landing is not None
    assert row.landing.state.value == "MERGED"
    # The same ending again changes nothing and sends nothing on.
    before = world.state[KEY]
    assert await world.deliver(reply) == []
    assert world.state[KEY] == before


async def test_dispatch_requires_one_exact_current_grant_setting_absent_is_unchanged() -> (
    None
):
    world = World(setting=None)
    (command,) = writes_of(await to_the_arm(world))
    assert command.window_number is None
    assert command.dispatch_id is None
    assert world.row().window is None
    assert '"window"' not in world.state[KEY][0]


OTHER = "PR_8"
WITHHELD: list[tuple[dict[str, Any], str]] = [
    ({"grants": 0}, "window_not_granted: no_grant"),
    ({"grants": 2}, "window_not_granted: second_grant"),
    ({"issued_at": now() + timedelta(hours=2)}, "window_not_granted: future_grant"),
    ({"expires_at": now() - timedelta(seconds=1)}, "window_not_granted: expired_grant"),
    ({"window_number": 2}, "window_not_granted: no_grant"),
    ({"repository": "OmniNode-ai/other"}, "window_not_granted: mismatch_repository"),
    ({"pr_number": 8}, "window_not_granted: mismatch_pr_number"),
    ({"pr_node_id": OTHER}, "window_not_granted: mismatch_pr_node_id"),
    ({"head_sha": "d" * 40}, "window_not_granted: mismatch_head_sha"),
    ({"base_ref": "main"}, "window_not_granted: mismatch_base_ref"),
    ({"ticket": "OMN-1"}, "window_not_granted: mismatch_ticket"),
    ({"dispatch_id": "d-1"}, "window_not_granted: mismatch_dispatch_id"),
    # Another pull request with the same head: the row is open for that one.
    ({"node": OTHER}, "window_not_this_change: not_the_windows_change"),
    ({"state": "unsent"}, "window_not_granted: window_not_open"),
    ({"state": "closed"}, "window_not_granted: window_not_open"),
]


@pytest.mark.parametrize(("over", "reason"), WITHHELD)
async def test_dispatch_requires_one_exact_current_grant_or_withholds(
    over: dict[str, Any], reason: str
) -> None:
    world = World()
    world.open_window(**over)
    emitted = await to_the_arm(world)
    assert writes_of(emitted) == []
    assert reasons(emitted) == [reason]
    row = world.row()
    assert row.effect_in_flight is None
    assert row.window is None
    assert row.pr_state_etag is None
    assert row.head_checks_etag is None
    assert world.writes == []


@pytest.mark.parametrize(
    ("broken", "reason"),
    [
        ("grant", "window_not_granted: malformed_grant"),
        ("row", "window_not_granted: binding_unreadable"),
        ("setting", "window_not_granted: setting_unreadable"),
    ],
)
async def test_dispatch_requires_one_exact_current_grant_unreadable(
    broken: str, reason: str
) -> None:
    world = World()
    world.open_window()
    if broken == "grant":
        world.store.put(f"landing_window|grant|{REPO}|1|g-0", "{}")
    elif broken == "row":
        world.store.put(ROW_KEY, "{}")
    else:
        world.setting_error = True
    emitted = await to_the_arm(world)
    assert writes_of(emitted) == []
    assert reasons(emitted) == [reason]


async def test_dispatch_requires_one_exact_current_grant_at_the_actual_tip() -> None:
    world = World()
    command = await granted_command(world)
    world.tip = "e" * 40
    reply = await world.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    done = await world.deliver(reply)
    assert world.writes == []
    row = world.row()
    assert row.window is not None
    assert row.window.outcome == "unsent"
    assert row.effect_in_flight is None
    assert reasons(done) == ["window_unsent"]
    assert world.window_row().state.value == "unsent"
    # The next decision for this change starts, and the used grant opens no send.
    again = await next_pass(world)
    assert writes_of(again) == []
    assert "window_not_granted: window_not_open" in reasons(again)


async def test_dispatch_requires_one_exact_current_grant_no_other_write() -> None:
    world = World()
    world.open_window(grants=0)
    emitted = await to_the_arm(world)
    emitted += await world.deliver(reconcile())
    assert [e for e in emitted if getattr(e, "dry_run", None) is False] == []
    assert writes_of(emitted) == []


# --- the four cases of the build condition -------------------------------------


@pytest.mark.parametrize("setting", [OFF, None])
async def test_dispatch_requires_one_exact_current_grant_stripped_window_id(
    setting: ModelPrLandingWindowSetting | None,
) -> None:
    world = World()
    command = await granted_command(world)
    world.setting = setting
    fields = command.model_dump(exclude_unset=True)
    del fields["window_number"], fields["dispatch_id"]
    stripped = ModelPrLandingGithubRequest.model_validate(fields)
    assert stripped.correlation_id == command.correlation_id
    await world.run_effect(stripped)
    assert world.writes == []


async def test_dispatch_requires_one_exact_current_grant_outbox_finalization() -> None:
    world = World()
    command = await granted_command(world)
    world.on_facts, world.on_facts_at = world.clear_outbox, 2
    reply = await world.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert (reply.reason.value, reply.detail) == ("window_refused", "mark_lost")
    await world.deliver(reply)
    assert world.writes == []
    row = world.row()
    assert row.window is not None
    assert row.window.outcome == "unsent"
    assert row.effect_in_flight is None


async def test_dispatch_requires_one_exact_current_grant_untagged_arm_refused() -> None:
    world = World(setting=None)
    (command,) = writes_of(await to_the_arm(world))
    world.setting = ON
    reply = await world.run_effect(command)
    done = await world.deliver(reply)
    assert world.writes == []
    assert reasons(done) == ["window_not_granted: write_outside_window"]
    row = world.row()
    assert row.effect_in_flight is None
    assert row.landing is not None
    assert row.landing.armed is None


# --- settlement, recovery, order and repetition --------------------------------


async def test_dispatch_requires_one_exact_current_grant_not_mine_clears_nothing() -> (
    None
):
    world = World()
    command = await granted_command(world)
    first = await world.run_effect(command)
    duplicate = await world.run_effect(command)
    assert isinstance(duplicate, ModelPrLandingGithubFailedIngress)
    assert duplicate.detail == "not_mine"
    before = world.state[KEY]
    assert await world.deliver(duplicate) == []
    assert world.state[KEY] == before
    await world.deliver(first)
    assert outcome(world) == "merged"
    assert len(world.merges) == 1


async def test_dispatch_requires_one_exact_current_grant_stale_before_the_effect() -> (
    None
):
    world = World()
    command = await granted_command(world)
    world.recover_stale()
    await world.deliver(reconcile())
    member = world.row().window
    assert member is not None
    assert member.outcome == "refused"
    # The late command finds its dispatch taken and sends nothing.
    late = await world.run_effect(command)
    assert isinstance(late, ModelPrLandingGithubFailedIngress)
    assert late.detail == "not_mine"
    await world.deliver(late)
    assert world.writes == []


@pytest.mark.parametrize("when", [1, 2])
async def test_dispatch_requires_one_exact_current_grant_stale_while_consumed(
    when: int,
) -> None:
    world = World()
    command = await granted_command(world)

    world.on_facts, world.on_facts_at = world.recover_stale, when
    reply = await world.run_effect(command)
    assert world.writes == [], "recovery before may-be-sent sends nothing"
    await world.deliver(reply)
    assert outcome(world) == "unsent"


async def test_dispatch_requires_one_exact_current_grant_owner_taken_over() -> None:
    world = World()
    command = await granted_command(world)

    def die() -> None:
        raise Crash

    world.on_facts = die
    with pytest.raises(Crash):
        await world.run_effect(command)
    assert world.window_row().state.value == "consumed"
    world.recover_stale()
    done = await world.deliver(reconcile())
    assert world.window_row().state.value == "unsent"
    assert outcome(world) == "unsent"
    assert reasons(done) == ["window_unsent"]
    assert world.writes == []


@pytest.mark.parametrize("answer_first", [True, False])
async def test_dispatch_requires_one_exact_current_grant_stale_after_send(
    answer_first: bool,
) -> None:
    world = World()
    command = await granted_command(world)
    reply = await world.run_effect(command)
    world.recover_stale()
    for message in (reply, reconcile()) if answer_first else (reconcile(), reply):
        await world.deliver(message)
    member = world.row().window
    assert member is not None
    assert (member.outcome, member.merge_commit_sha) == ("merged", COMMIT)
    assert len(world.merges) == 1


async def test_dispatch_requires_one_exact_current_grant_crash_at_send() -> None:
    world = World(setting=ON)
    command = await granted_command(world)
    world.answer = "crash"
    with pytest.raises(Crash):
        await world.run_effect(command)
    assert world.window_row().state.value == "may_be_sent"
    world.recover_stale()
    world.setting = OFF  # withdrawn: it reads back and settles, never sends
    await world.deliver(reconcile())
    member = world.row().window
    assert member is not None
    assert member.outcome == "uncertain"
    assert world.window_row().state.value == "uncertain"
    # No further write for this change, whatever the flight field says.
    emitted = await world.deliver(reconcile()) + await world.deliver(prompt())
    assert writes_of(emitted) == []
    assert len(world.merges) == 1


@pytest.mark.parametrize("merge_first", [True, False])
async def test_dispatch_requires_one_exact_current_grant_merge_observation_order(
    merge_first: bool,
) -> None:
    world = World()
    command = await granted_command(world)
    reply = await world.run_effect(command)
    observed = merged_event()
    order = (observed, reply) if merge_first else (reply, observed)
    emitted: list[BaseModel] = []
    for message in (*order, *order):
        emitted += await world.deliver(message)
    assert kinds(emitted).count("ModelPrLandingMerged") == 1
    member = world.row().window
    assert member is not None
    assert (member.outcome, member.merge_commit_sha) == ("merged", COMMIT)


# --- the mismatch's own reason -------------------------------------------------


async def test_dispatch_requires_one_exact_current_grant_mismatch_settles() -> None:
    """A real serialized failure: the row moved to another change before the send."""
    world = World()
    command = await granted_command(world)
    world.store.put(
        ROW_KEY,
        world.window_row().model_copy(update={"pr_node_id": OTHER}).model_dump_json(),
    )
    reply = await world.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert reply.reason.value == "window_not_this_change"
    done = await world.deliver(reply)
    assert reasons(done) == ["window_not_this_change"]
    row = world.row()
    assert row.effect_in_flight is None
    assert row.window is not None
    assert row.window.outcome == "refused"


async def test_dispatch_requires_one_exact_current_grant_mismatch_wrong_operation() -> (
    None
):
    world = World(setting=None)
    (read,) = requests_in(await world.deliver(prompt()))
    wrong = ModelPrLandingGithubFailedIngress(
        correlation_id=read.correlation_id,
        operation=read.operation,
        mode=read.mode,
        repository=REPO,
        pr_number=PR,
        head_sha=read.head_sha,
        reason="window_not_this_change",
        detail="not_the_windows_change",
        http_status=None,
        retry_after_seconds=None,
        pr_state=None,
        quota=None,
    )
    before = world.state[KEY]
    assert await world.deliver(wrong) == []
    assert world.state[KEY] == before


@pytest.mark.parametrize(
    "invented",
    [
        {"http_status": 200},
        {
            "quota": {
                "limit": 5000,
                "remaining": 4000,
                "used": 1000,
                "reset": 1790496983,
                "resource": "core",
                "identity": "GITHUB_TOKEN",
            }
        },
        {
            "pr_state": {
                "pr_number": PR,
                "head_sha": HEAD,
                "base_ref": "dev",
                "state": "open",
                "merged": False,
                "draft": False,
                "title": "x",
                "labels": (),
                "auto_merge_armed": False,
                "pr_node_id": NODE,
            }
        },
        {"reason": "gate_withheld", "detail": "window_not_this_change"},
    ],
)
async def test_dispatch_requires_one_exact_current_grant_invented_reading_refused(
    invented: dict[str, object],
) -> None:
    fields: dict[str, object] = {
        "correlation_id": uuid4(),
        "operation": "arm_auto_merge",
        "mode": "enforce",
        "repository": REPO,
        "pr_number": PR,
        "head_sha": HEAD,
        "reason": "window_not_this_change",
        "detail": "not_the_windows_change",
        "http_status": None,
        "retry_after_seconds": None,
        "pr_state": None,
        "quota": None,
    }
    fields.update(invented)
    if fields["reason"] == "gate_withheld":
        fields["pr_state"] = {
            "pr_number": PR,
            "head_sha": HEAD,
            "base_ref": "dev",
            "state": "open",
            "merged": False,
            "draft": False,
            "title": "x",
            "labels": (),
            "auto_merge_armed": False,
            "pr_node_id": NODE,
        }
        fields["quota"] = {
            "limit": 5000,
            "remaining": 4000,
            "used": 1000,
            "reset": 1790496983,
            "resource": "core",
            "identity": "GITHUB_TOKEN",
        }
    with pytest.raises(ValidationError):
        ModelPrLandingGithubFailedIngress.model_validate(fields)


async def test_dispatch_requires_one_exact_current_grant_two_at_once() -> None:
    world = World()
    command = await granted_command(world)
    replies = await asyncio.gather(world.run_effect(command), world.run_effect(command))
    for reply in replies:
        await world.deliver(reply)
    assert len(world.merges) == 1
    assert outcome(world) == "merged"


@pytest.mark.parametrize(("setting", "sent"), [(None, True), (ON, False)])
async def test_dispatch_requires_one_exact_current_grant_no_companion_command(
    setting: ModelPrLandingWindowSetting | None, sent: bool
) -> None:
    world = World(setting=setting)
    world.companion_needed = True
    (read,) = requests_in(await world.deliver(prompt()))
    emitted = await world.deliver(answer(read, pr_state=pr_fact()))
    companions = [
        e for e in emitted if type(e).__name__ == "ModelPrLifecycleFixCommand"
    ]
    assert bool(companions) is sent


@pytest.mark.parametrize(("setting", "sent"), [(None, True), (ON, False)])
async def test_dispatch_requires_one_exact_current_grant_no_disarm(
    setting: ModelPrLandingWindowSetting | None, sent: bool
) -> None:
    world = World(setting=None)
    world.disarm_enforced = True
    (command,) = writes_of(await to_the_arm(world))
    await world.deliver(answer(command))
    world.setting = setting
    (read,) = requests_in(await world.deliver(prompt()))
    emitted = await world.deliver(
        answer(read, pr_state=pr_fact(draft=True, auto_merge_armed=True))
    )
    assert [r.operation.value for r in writes_of(emitted)] == (
        ["disarm"] if sent else []
    )
    if not sent:
        assert world.row().effect_in_flight is None


async def test_dispatch_requires_one_exact_current_grant_ending_never_delivered() -> (
    None
):
    world = World()
    command = await granted_command(world)
    world.tip = "e" * 40
    await world.run_effect(command)  # ended unsent; its message is lost
    world.recover_stale()
    done = await world.deliver(reconcile())
    assert outcome(world) == "unsent"
    assert reasons(done) == ["window_unsent"]
    again = await world.deliver(reconcile())
    assert reasons(again) == []


async def test_dispatch_requires_one_exact_current_grant_old_ending_after_reopen() -> (
    None
):
    world = World()
    command = await granted_command(world)
    world.tip = "e" * 40
    reply = await world.run_effect(command)
    await world.deliver(reply)
    before = world.state[KEY]
    second = window_dispatch_id(KEY, 2, HEAD)
    world.open_window(row_window=2, window_number=2, dispatch_id=second)
    assert await world.deliver(reply) == []
    assert world.state[KEY] == before


@pytest.mark.parametrize("refuser", ["kill_switch", "policy", "quota"])
async def test_dispatch_requires_one_exact_current_grant_and_others_still_refuse(
    refuser: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A matching grant opens nothing the kill switch, policy or quota closes."""
    world = World()
    command = await granted_command(world)
    if refuser == "kill_switch":
        config = load_contract_config()
        stopped = dataclasses.replace(
            config,
            arm_policy=config.arm_policy.model_copy(update={"kill_switch": True}),
        )
        for module in (
            "node_pr_landing_github_effect.handlers.handler_pr_landing_github",
            "node_pr_landing_orchestrator.orchestration.mutation_gate",
        ):
            monkeypatch.setattr(
                f"omnimarket.nodes.{module}.load_contract_config", lambda: stopped
            )
    elif refuser == "policy":
        monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "dry_run")
    else:
        world.quota_left = 10
    reply = await world.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    named = {"kill_switch": "kill_switch", "policy": "admission_changed"}
    assert reply.detail == named.get(refuser, "gate_refused")
    assert world.writes == []
    await world.deliver(reply)
    assert outcome(world) == "unsent"


async def test_dispatch_requires_one_exact_current_grant_for_that_tip() -> None:
    """The issue snapshot matches the live tip; only the grant names another one."""
    world = World()
    world.open_window(base_sha="f" * 40)
    (command,) = writes_of(await to_the_arm(world))
    reply = await world.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert reply.detail == "mismatch_base_sha"
    await world.deliver(reply)
    assert world.writes == []
    assert outcome(world) == "unsent"


async def test_dispatch_requires_one_exact_current_grant_no_credit_without_commit() -> (
    None
):
    world = World()
    command = await granted_command(world)
    reply = await world.run_effect(command)
    row = world.window_row().model_copy(update={"merge_commit_sha": None})
    world.store.put(ROW_KEY, row.model_dump_json())
    done = await world.deliver(reply)
    assert "ModelPrLandingMerged" not in kinds(done)
    assert outcome(world) == "uncertain"


async def test_dispatch_requires_one_exact_current_grant_of_that_window() -> None:
    """A grant filed with the open window that names another window."""
    world = World()
    world.open_window()
    key = f"landing_window|grant|{REPO}|1|g-0"
    grant = ModelPrLandingWindowGrant.model_validate_json(world.store.rows[key][0])
    world.store.put(
        key, grant.model_copy(update={"window_number": 2}).model_dump_json()
    )
    emitted = await to_the_arm(world)
    assert writes_of(emitted) == []
    assert reasons(emitted) == ["window_not_granted: no_grant"]


async def test_dispatch_requires_one_exact_current_grant_uncertain_blocks_new_head() -> (
    None
):
    """After an uncertain end, a new head and a withdrawn setting still send nothing."""
    world = World()
    command = await granted_command(world)
    world.answer = "lost"
    await world.deliver(await world.run_effect(command))
    assert outcome(world) == "uncertain"
    world.setting = OFF
    head = "9" * 40
    emitted = await next_pass(world, head=head)
    judged = ModelPrLandingGoalJudgedIngress.model_validate(
        {
            "correlation_id": str(uuid4()),
            "repository": REPO,
            "pr_number": PR,
            "head_sha": head,
            "verdict": "admitted",
            "observed_at": now() + timedelta(minutes=11),
        }
    )
    emitted += await world.deliver(judged)
    emitted += await next_pass(world, head=head, minutes=20)
    landing = world.row().landing
    assert landing is not None
    assert landing.head_sha == head
    assert [r for r in writes_of(emitted) if r.mode.value == "enforce"] == []


# --- the grant rules of the two halves ----------------------------------------

_GRANT_KEY = f"landing_window|grant|{REPO}|1|g-0"


def _change_grant(world: World, changes: dict[str, object] | str | None) -> None:
    """Rewrite the stored grant; None removes it, a string replaces it whole."""
    stored, _ = world.store.rows[_GRANT_KEY]
    if changes is None:
        del world.store.rows[_GRANT_KEY]
    elif isinstance(changes, str):
        world.store.put(_GRANT_KEY, changes)
    else:
        world.store.put(_GRANT_KEY, json.dumps({**json.loads(stored), **changes}))


def _twin_grant(world: World) -> None:
    stored, _ = world.store.rows[_GRANT_KEY]
    twin = {**json.loads(stored), "grant_id": "g-1"}
    world.store.put(f"landing_window|grant|{REPO}|1|g-1", json.dumps(twin))


async def _answer_of_the_orchestrator(change: Callable[[World], None]) -> str | None:
    """None when the merge command is issued, else the refusal it names."""
    world = World()
    world.open_window()
    change(world)
    emitted = await to_the_arm(world)
    if writes_of(emitted):
        return None
    (reason,) = reasons(emitted)
    assert reason.startswith("window_not_granted: ")
    return reason.removeprefix("window_not_granted: ")


async def _answer_of_the_writing_part(change: Callable[[World], None]) -> str | None:
    """None when the merge is sent, else the refusal it names."""
    world = World()
    command = await granted_command(world)
    change(world)
    reply = await world.run_effect(command)
    if isinstance(reply, ModelPrLandingGithubCompletedIngress):
        assert len(world.merges) == 1
        return None
    assert world.writes == []
    return reply.detail


def _leave_as_is(world: World) -> None:
    del world  # the exact grant, unchanged


def _remove_grant(world: World) -> None:
    _change_grant(world, None)


def _break_grant(world: World) -> None:
    _change_grant(world, "{")


def _hours(offset: int) -> str:
    return (now() + timedelta(hours=offset)).isoformat()


def _grant(**changes: object) -> Callable[[World], None]:
    return lambda world: _change_grant(world, changes)


# Each row is one stored grant and the one answer both halves must give to it.
_SAME_ANSWER: dict[str, tuple[Callable[[World], None], str | None]] = {
    "exact": (_leave_as_is, None),
    "missing": (_remove_grant, "no_grant"),
    "second": (_twin_grant, "second_grant"),
    "malformed": (_break_grant, "malformed_grant"),
    "other_method": (_grant(method="MERGE"), "malformed_grant"),
    "future": (_grant(issued_at=_hours(1), expires_at=_hours(2)), "future_grant"),
    "expired": (_grant(issued_at=_hours(-2), expires_at=_hours(-1)), "expired_grant"),
    "other_window": (_grant(window_number=2), "no_grant"),
    "repository": (_grant(repository="OmniNode-ai/other"), "mismatch_repository"),
    "number": (_grant(pr_number=PR + 1), "mismatch_pr_number"),
    "node_id": (_grant(pr_node_id="PR_8"), "mismatch_pr_node_id"),
    "head": (_grant(head_sha="d" * 40), "mismatch_head_sha"),
    "base_branch": (_grant(base_ref="main"), "mismatch_base_ref"),
    "ticket": (_grant(ticket="OMN-1"), "mismatch_ticket"),
    "dispatch": (_grant(dispatch_id="other"), "mismatch_dispatch_id"),
}

# Two things only the writing part reads: the actual base tip and the digest.
# The orchestrator issues the command and the writing part refuses it.
_ONLY_THE_WRITING_PART: dict[str, tuple[Callable[[World], None], str]] = {
    "base_tip": (_grant(base_sha="d" * 40), "mismatch_base_sha"),
    "digest": (_grant(admission_digest="0" * 64), "admission_digest_wrong"),
}


@pytest.mark.parametrize("name", _SAME_ANSWER)
async def test_dispatch_requires_one_exact_current_grant_same_answer_in_both_halves(
    name: str,
) -> None:
    change, expected = _SAME_ANSWER[name]
    assert await _answer_of_the_orchestrator(change) == expected
    assert await _answer_of_the_writing_part(change) == expected


@pytest.mark.parametrize("name", _ONLY_THE_WRITING_PART)
async def test_dispatch_requires_one_exact_current_grant_read_only_at_the_send(
    name: str,
) -> None:
    change, expected = _ONLY_THE_WRITING_PART[name]
    assert await _answer_of_the_orchestrator(change) is None
    assert await _answer_of_the_writing_part(change) == expected


# --- the setting record is deleted while one window is open -------------------


@pytest.mark.parametrize("back", [ON, OFF], ids=["back_on", "back_off"])
@pytest.mark.parametrize("sent", [False, True], ids=["before_send", "after_send"])
async def test_dispatch_requires_one_exact_current_grant_setting_deleted(
    sent: bool, back: ModelPrLandingWindowSetting
) -> None:
    """Deleted, not switched off: nothing is sent; the next readable pass settles.

    The reply is consumed while the record is absent, and every later message
    rewrites the row, so the runtime's stale sweep need never release the
    flight. The row therefore remembers that its answer came.
    """
    world = World()
    command = await granted_command(world)
    if sent:
        reply = await world.run_effect(command)
        world.setting = None
    else:
        world.setting = None
        reply = await world.run_effect(command)
    writes = len(world.writes)
    assert writes == (1 if sent else 0)

    assert writes_of(await world.deliver(reply)) == []
    emitted = [e for i in range(1, 4) for e in await next_pass(world, minutes=10 * i)]
    assert writes_of(emitted) == []
    assert (outcome(world), len(world.writes)) == (None, writes)

    world.setting = back
    emitted = await next_pass(world, minutes=100)
    assert outcome(world) == ("merged" if sent else "refused")
    assert len(world.writes) == writes
    assert world.merges == world.writes
    if sent:
        member = world.row().window
        assert member is not None
        assert member.merge_commit_sha == COMMIT


async def test_dispatch_requires_one_exact_current_grant_unread_not_mine_waits() -> (
    None
):
    """Another command's refusal is no answer of ours, even while unreadable."""
    world = World()
    command = await granted_command(world)
    await world.run_effect(command)
    duplicate = await world.run_effect(command)
    world.setting = None
    assert writes_of(await world.deliver(duplicate)) == []
    member = world.row().window
    assert member is not None
    assert member.answered is False


async def test_dispatch_requires_one_exact_current_grant_unreadable_store_reply() -> (
    None
):
    """A store that does not answer loses no reply either."""
    world = World()
    command = await granted_command(world)
    reply = await world.run_effect(command)
    real = world.store.load

    def down(key: str) -> Stored:
        raise OSError("the store does not answer")

    world.store.load = down
    assert writes_of(await world.deliver(reply)) == []
    assert outcome(world) is None
    world.store.load = real
    await next_pass(world, minutes=10)
    assert outcome(world) == "merged"
    assert len(world.merges) == 1


async def test_dispatch_requires_one_exact_current_grant_noted_reply_takes_nothing() -> (
    None
):
    """A noted reply settles as a read one would: a held dispatch is not taken over."""
    world = World()
    command = await granted_command(world)
    reply = await world.run_effect(command)
    world.setting = None
    await world.deliver(reply)
    world.setting = ON
    held = ModelPrLandingWindowRow.model_validate(
        {**world.window_row().model_dump(), "state": "consumed"}
    )
    world.store.put(ROW_KEY, held.model_dump_json())
    await next_pass(world, minutes=10)
    assert world.window_row().state.value == "consumed"
    assert outcome(world) is None
