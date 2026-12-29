# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The writing part's merge lane: which merges may go out, asked twice (OMN-28609).

Every case gives the writing part its command directly and counts the requests
that reach the recording source host, by operation.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_membership import (
    ModelPrLandingWindowMembership,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubOperation,
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import mutation_gate
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    encode_row,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.write_authorization import (
    PendingAnswer,
)

from .test_pr_landing_window_road_omn_28609 import (
    ACTIVE,
    HEAD,
    NODE,
    REPO,
    ROW_KEY,
    Crash,
    MemoryStore,
    World,
    command,
    grant_key,
    open_window,
    plain,
    refusal,
    row,
)


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


SHIPPED = handler_module._CONTRACT_PATH
DENIED = "mutation_not_authorized"
RECORD_KEY = f"landing_window|dispatch|{REPO}|1|d-1"
GOVERNED = [("arm_auto_merge", {"pr_node_id": NODE}), ("enqueue", {"pr_node_id": NODE})]
UNGOVERNED = [
    ("comment", {"comment_body": "x"}),
    ("rerun_runs", {"run_ids": (5,)}),
    ("update_branch", {}),
]


def set_lane(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, word: str | None) -> None:
    """The shipped contract with another ``merge_lane`` word, or none."""
    contract = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    section = contract.get("landing_config", {})
    section.pop("merge_lane", None)
    if word is not None:
        section["merge_lane"] = word
    contract["landing_config"] = section
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(contract), encoding="utf-8")
    monkeypatch.setattr(handler_module, "_CONTRACT_PATH", path)


def empty_world(setting: Any = None) -> World:
    world = World(MemoryStore())
    world.setting = setting
    return world


def opened() -> World:
    store = MemoryStore()
    open_window(store)
    return World(store)


# --- M1, M2: the word and the governed operations -----------------------------


@pytest.mark.parametrize(("operation", "extra"), GOVERNED)
@pytest.mark.parametrize("setting", [None, ACTIVE], ids=["no_record", "active"])
async def test_window_refuses_every_other_mutation_governed_without_number(
    operation: str, extra: dict[str, object], setting: Any
) -> None:
    """The contract as shipped: no unnumbered merge, arm or enqueue goes out."""
    world = empty_world(setting)
    result = await world.handler().handle(plain(operation, **extra))
    assert refusal(result) == "write_outside_window"
    assert world.sent == []


@pytest.mark.parametrize("word", [None, "Windowed", "ORDINARY", "both", ""])
async def test_window_refuses_every_other_mutation_unknown_lane_word(
    word: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    set_lane(monkeypatch, tmp_path, word)
    world = empty_world()
    result = await world.handler().handle(plain("arm_auto_merge", pr_node_id=NODE))
    assert refusal(result) == "write_outside_window"
    assert world.sent == []
    await world.handler().handle(plain("read_pr_state"))
    assert [r.method for r in world.sent] == ["GET"]


def test_window_refuses_every_other_mutation_governed_set_is_closed() -> None:
    """A new operation is governed until somebody lists it as not."""
    governed = {
        op
        for op in EnumPrLandingGithubOperation
        if op not in handler_module._UNGOVERNED_OPERATIONS
    }
    assert governed == {
        EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
        EnumPrLandingGithubOperation.ENQUEUE,
    }


# --- M4, M5: what stays as it is ----------------------------------------------


@pytest.mark.parametrize(("operation", "extra"), UNGOVERNED)
async def test_window_refuses_every_other_mutation_leaves_other_writes(
    operation: str, extra: dict[str, object]
) -> None:
    world = empty_world()
    result = await world.handler().handle(plain(operation, **extra))
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len([r for r in world.sent if r.method != "GET"]) == 1


async def test_window_refuses_every_other_mutation_ordinary_lane_as_before(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    set_lane(monkeypatch, tmp_path, "ordinary")
    world = empty_world()
    result = await world.handler().handle(plain("arm_auto_merge", pr_node_id=NODE))
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(world.merges) == 1
    numbered = empty_world()
    assert refusal(await numbered.handler().handle(command())) == (
        "write_outside_window"
    )
    assert numbered.sent == []


async def test_window_refuses_every_other_mutation_ordinary_lane_binds_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    set_lane(monkeypatch, tmp_path, "ordinary")
    world = empty_world(ACTIVE)
    result = await world.handler().handle(plain("arm_auto_merge", pr_node_id=NODE))
    assert refusal(result) == "write_outside_window"
    assert world.sent == []


async def test_window_refuses_every_other_mutation_switched_on_during_arm_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The ordinary arm asks the window right before sending."""
    set_lane(monkeypatch, tmp_path, "ordinary")
    world = empty_world()

    def switch_on() -> None:
        world.setting = ACTIVE

    world.on_facts = switch_on
    result = await world.handler().handle(plain("arm_auto_merge", pr_node_id=NODE))
    assert refusal(result) == "write_outside_window"
    assert world.merges == []


# --- M6: the strict record -----------------------------------------------------


def stored_record(monkeypatch: pytest.MonkeyPatch, document: dict[str, object]) -> None:
    """The real reader over a store that holds this document."""
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_a, **_k: object(),
    )
    monkeypatch.setattr(
        customer_path_settings, "document_from_store", lambda *_a, **_k: document
    )


BAD_RECORDS = [
    {"active": "false", "store_connect_timeout_seconds": 5},
    {"active": "true", "store_connect_timeout_seconds": 5},
    {"active": 0, "store_connect_timeout_seconds": 5},
    {"active": 1, "store_connect_timeout_seconds": 5},
    {"active": True, "store_connect_timeout_seconds": True},
    {"active": True, "store_connect_timeout_seconds": "5"},
    {"active": True, "store_connect_timeout_seconds": 0},
    {"active": True, "store_connect_timeout_seconds": 5.0},
]


@pytest.mark.parametrize("document", BAD_RECORDS)
async def test_window_refuses_every_other_mutation_record_read_strictly(
    document: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    stored_record(monkeypatch, document)
    store = MemoryStore()
    open_window(store)
    world = World(store)
    handler = handler_module.HandlerPrLandingGithubEffect(
        world,
        gate_facts_factory=world.facts,
        command_pending=world.command_pending,
        window_store=lambda _setting: store,
        load_landing=world.load_landing,
    )
    result = await handler.handle(command())
    assert refusal(result) == "setting_unreadable"
    assert world.sent == []


async def test_window_refuses_every_other_mutation_word_false_keeps_comment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stored_record(monkeypatch, BAD_RECORDS[0])
    world = empty_world()
    handler = handler_module.HandlerPrLandingGithubEffect(world)
    result = await handler.handle(plain("comment", comment_body="x"))
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(world.sent) == 1


# --- M3: asked again, after the guarded write ----------------------------------


def during_mark(world: World, after: Any = None, before: Any = None) -> None:
    """Run a step around the guarded write that notes the request may be sent."""
    inner = world.store.compare_and_set_guarded

    def guarded(*args: Any, **kwargs: Any) -> bool:
        if before is not None:
            before()
        landed = inner(*args, **kwargs)
        if after is not None:
            after()
        return landed

    world.store.compare_and_set_guarded = guarded


def withdraw(world: World) -> None:
    world.setting = None


def deactivate(world: World) -> None:
    world.setting = ACTIVE.model_copy(update={"active": False})


def expire(world: World) -> None:
    payload = json.loads(world.store.load(grant_key("g-1")).payload)
    payload["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    world.store.put(grant_key("g-1"), json.dumps(payload))


def second_grant(world: World) -> None:
    payload = json.loads(world.store.load(grant_key("g-1")).payload)
    payload["grant_id"] = "g-2"
    world.store.put(grant_key("g-2"), json.dumps(payload))


def other_grant(world: World) -> None:
    """A different grant, valid on its own, in place of the admitted one."""
    payload = json.loads(world.store.load(grant_key("g-1")).payload)
    payload["issuer"] = "another person"
    world.store.put(grant_key("g-1"), json.dumps(payload))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (withdraw, "write_outside_window"),
        (deactivate, "write_outside_window"),
        (expire, "expired_grant"),
        (second_grant, "second_grant"),
        (other_grant, "admission_changed"),
    ],
)
async def test_window_refuses_every_other_mutation_change_during_the_mark(
    change: Any, reason: str
) -> None:
    world = opened()
    during_mark(world, after=lambda: change(world))
    result = await world.handler().handle(command())
    assert refusal(result) == reason
    assert world.merges == []
    assert (row(world.store).state.value, row(world.store).reason) == ("unsent", reason)
    assert json.loads(world.store.load(RECORD_KEY).payload)["outcome"] == "holds"
    world.setting = ACTIVE
    assert refusal(await world.handler().handle(command())) == "not_mine"
    assert world.merges == []


def recover(world: World) -> None:
    """Recovery takes the marked row under a new execution number."""
    taken = row(world.store).model_copy(
        update={
            "state": EnumPrLandingWindowState.UNCERTAIN,
            "execution_id": "recovery",
        }
    )
    world.store.put(ROW_KEY, taken.model_dump_json())


@pytest.mark.parametrize("record", ["kept", "gone"])
async def test_window_refuses_every_other_mutation_recovery_took_the_row(
    record: str,
) -> None:
    world = opened()

    def both() -> None:
        recover(world)
        if record == "gone":
            withdraw(world)

    during_mark(world, after=both)
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert world.merges == []
    assert (row(world.store).state.value, row(world.store).execution_id) == (
        "uncertain",
        "recovery",
    )


@pytest.mark.parametrize(
    ("committed", "state"), [(False, "may_be_sent"), (True, "unsent")]
)
async def test_window_refuses_every_other_mutation_settling_write_lost(
    committed: bool, state: str
) -> None:
    world = opened()
    store = world.store
    inner = store.compare_and_set

    def lose(key: str, expected: int, new: int, payload: str) -> bool:
        if '"unsent"' in payload:
            if committed:
                inner(key, expected, new, payload)
            raise OSError("the answer of the write is lost")
        return inner(key, expected, new, payload)

    during_mark(world, after=lambda: withdraw(world))
    store.compare_and_set = lose
    result = await world.handler().handle(command())
    assert refusal(result) == "write_outside_window"
    assert world.merges == []
    assert row(store).state.value == state
    world.setting = ACTIVE
    assert refusal(await world.handler().handle(command())) == "not_mine"
    assert world.merges == []


async def test_window_refuses_every_other_mutation_death_before_last_look() -> None:
    world = opened()

    def die() -> None:
        raise Crash

    during_mark(world, after=die)
    with pytest.raises(Crash):
        await world.handler().handle(command())
    assert row(world.store).state.value == "may_be_sent"
    assert refusal(await world.handler().handle(command())) == "not_mine"
    assert world.merges == []


async def test_window_refuses_every_other_mutation_only_the_holder_settles() -> None:
    world = opened()
    during_mark(world, after=lambda: (_ for _ in ()).throw(Crash()))
    with pytest.raises(Crash):
        await world.handler().handle(command())
    marked = row(world.store)
    version = world.store.load(ROW_KEY).version
    settle = handler_module._settle_unsent_after_mark
    for execution, at in (("another", version), (marked.execution_id, version - 1)):
        assert not settle(world.store, ROW_KEY, at, execution, "mark_lost")
    assert row(world.store).state.value == "may_be_sent"
    assert settle(world.store, ROW_KEY, version, marked.execution_id, "mark_lost")
    assert row(world.store).state.value == "unsent"


@pytest.mark.parametrize("state", ["inactive", "gone"])
async def test_window_refuses_every_other_mutation_record_off_at_entry(
    state: str,
) -> None:
    world = opened()
    (deactivate if state == "inactive" else withdraw)(world)
    result = await world.handler().handle(command())
    assert refusal(result) == "write_outside_window"
    assert world.sent == []


async def test_window_refuses_every_other_mutation_stripped_number() -> None:
    world = opened()
    result = await world.handler().handle(
        plain(
            "arm_auto_merge", pr_node_id=NODE, correlation_id=command().correlation_id
        )
    )
    assert refusal(result) == "write_outside_window"
    assert world.sent == []


def test_window_refuses_every_other_mutation_no_numbered_enqueue() -> None:
    with pytest.raises(ValueError, match="one squash"):
        command(operation="enqueue")


# --- AC4: the read-back and the repeated row read ------------------------------


async def test_grant_survives_race_crash_and_replay_open_change_with_test_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open change carries a test merge commit; it is not a merge."""
    store = MemoryStore()
    open_window(store)
    world = World(store, answer="lost")
    inner = world.send

    async def with_test_commit(request: Any) -> Any:
        response = await inner(request)
        if request.method == "GET" and "/pulls/" in request.path:
            body = {**response.body, "merged": False, "merge_commit_sha": "d" * 40}
            return response.model_copy(update={"body": body})
        return response

    monkeypatch.setattr(world, "send", with_test_commit)
    assert refusal(await world.handler().handle(command())) == "outcome_uncertain"
    assert (row(store).state.value, row(store).merge_commit_sha) == ("uncertain", None)


async def test_grant_survives_race_crash_and_replay_second_row_read_asks_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Version 2 is stored before the pending check reads again: nothing goes out."""
    set_lane(monkeypatch, tmp_path, "ordinary")
    world = empty_world()
    reads: list[int] = []

    async def load_landing(key: str) -> tuple[str, int]:
        payload, _ = await world.load_landing(key)
        reads.append(len(reads) + 1)
        row_ = ModelPrLandingWorkflowRow.model_validate_json(payload)
        return encode_row(row_), reads[-1]

    async def pending(command_: Any, _state: object, *, load: Any) -> PendingAnswer:
        await load(f"{REPO}#7")
        second = await load(f"{REPO}#7")
        if second is None or second[1] != 1:
            return PendingAnswer(command=command_, refusal=DENIED)
        return await world.command_pending(command_)

    monkeypatch.setattr(handler_module, "is_command_pending", pending)
    handler = handler_module.HandlerPrLandingGithubEffect(
        world,
        gate_facts_factory=world.facts,
        window_setting=world.read_setting,
        load_landing=load_landing,
    )
    result = await handler.handle(plain("arm_auto_merge", pr_node_id=NODE))
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.detail == "mutation_not_authorized"
    assert world.merges == []
    reads.clear()

    async def held_at_one(command_: Any, _state: object, *, load: Any) -> PendingAnswer:
        await load(f"{REPO}#7")
        return await world.command_pending(command_)

    monkeypatch.setattr(handler_module, "is_command_pending", held_at_one)
    sent = await handler.handle(plain("arm_auto_merge", pr_node_id=NODE))
    assert isinstance(sent, ModelPrLandingGithubCompleted), sent
    assert len(world.merges) == 1


# --- AC1: the policy refusal binds the window road -----------------------------


async def test_dispatch_requires_one_exact_current_grant_policy_still_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The base leaves the served bases after the command was issued."""
    config = load_contract_config()
    changed = type(config)(
        **{**vars_of(config), "served_base_refs": frozenset({"main"})}
    )
    monkeypatch.setattr(mutation_gate, "load_contract_config", lambda: changed)
    world = opened()
    assert refusal(await world.handler().handle(command())) == "gate_refused"
    assert world.merges == []


def vars_of(config: Any) -> dict[str, Any]:
    return {name: getattr(config, name) for name in config.__dataclass_fields__}


# --- the five cases of the last re-read ----------------------------------------


class Reread:
    """The workflow row as versions 17, then 18 once something commits it."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.version = 17
        self.marks = 0
        self.reads_back = 0
        world.store.workflow_version = 17
        world.loader = self.load
        inner = world.store.compare_and_set_guarded

        def guarded(*args: Any, **kwargs: Any) -> bool:
            landed = inner(*args, **kwargs)
            self.marks += int(landed)
            return landed

        world.store.compare_and_set_guarded = guarded

    async def load(self, key: str) -> tuple[str, int]:
        payload, _ = await self.world.load_landing(key)
        return payload, self.version

    def commit_18(self) -> None:
        self.version = 18
        self.world.store.workflow_version = 18

    def handler(self) -> Any:
        return handler_module.HandlerPrLandingGithubEffect(
            self.world,
            gate_facts_factory=self.world.facts,
            command_pending=self.world.command_pending,
            window_setting=self.world.read_setting,
            window_store=lambda _setting: self.world.store,
            load_landing=self.load,
        )

    def counts(self) -> tuple[int, int, int]:
        reads = [
            r for r in self.world.sent if r.method == "GET" and "/pulls/" in r.path
        ]
        return self.marks, len(self.world.merges), len(reads)


async def test_target_or_admission_changes_before_send_case_nothing_changes() -> None:
    reread = Reread(opened())
    result = await reread.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert reread.counts() == (1, 1, 0)


@pytest.mark.parametrize("held", [True, False], ids=["hold", "same_judgment"])
async def test_target_or_admission_changes_before_send_case_row_moved(
    held: bool,
) -> None:
    reread = Reread(opened())

    def change() -> None:
        if held:
            reread.world.goal = "held"
        reread.commit_18()

    reread.world.on_arm_look = change
    result = await reread.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.detail == (
        "goal_held" if held else "mutation_not_authorized: row_moved"
    )
    assert reread.counts() == (0, 0, 0)


async def test_target_or_admission_changes_before_send_case_commit_before_mark() -> (
    None
):
    reread = Reread(opened())
    during_mark(reread.world, before=reread.commit_18)
    assert refusal(await reread.handler().handle(command())) == "mark_lost"
    assert reread.counts() == (0, 0, 0)


async def test_target_or_admission_changes_before_send_case_reply_lost() -> None:
    reread = Reread(opened())
    reread.world.answer = "lost"
    assert refusal(await reread.handler().handle(command())) == "outcome_uncertain"
    assert refusal(await reread.handler().handle(command())) == "not_mine"
    assert reread.counts() == (1, 1, 1)


async def test_target_or_admission_changes_before_send_order_of_the_last_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row read is last before the mark; setting and grant are read after it."""
    world = opened()
    events: list[str] = []
    real_config = load_contract_config
    real_section = handler_module.contract_section
    store = world.store
    prefix, guarded = store.load_prefix, store.compare_and_set_guarded

    def note(name: str, value: Any) -> Any:
        events.append(name)
        return value

    async def load(key: str) -> tuple[str, int]:
        events.append("row")
        return await world.load_landing(key)

    world.loader = load

    for module in (handler_module, mutation_gate):
        monkeypatch.setattr(
            module,
            "load_contract_config",
            lambda: note("config", real_config()),
        )
    store.load_prefix = lambda p: note("grant", prefix(p))
    store.compare_and_set_guarded = lambda *a, **k: note("mark", guarded(*a, **k))
    handler = handler_module.HandlerPrLandingGithubEffect(
        world,
        gate_facts_factory=world.facts,
        command_pending=world.command_pending,
        window_setting=lambda: note("setting", ACTIVE),
        window_store=lambda _setting: store,
        load_landing=load,
    )
    monkeypatch.setattr(
        handler_module,
        "contract_section",
        lambda *a: note("config", real_section(*a)),
    )
    monkeypatch.setattr(handler, "floor_refusal", lambda *_: note("quota", None))
    inner = world.send

    async def send(request: Any) -> Any:
        if "mergePullRequest(" in json.dumps(request.body):
            events.append("merge")
        return await inner(request)

    monkeypatch.setattr(world, "send", send)
    result = await handler.handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    mark = events.index("mark")
    assert events[mark - 1] == "row", events
    between = events[mark + 1 : events.index("merge")]
    assert "setting" in between, events
    assert "grant" in between, events


@pytest.mark.parametrize("member", [True, False], ids=["window_dispatch", "other"])
async def test_window_refuses_every_other_mutation_stripped_number_ordinary_lane(
    member: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A window dispatch whose number was taken off never goes as an ordinary arm."""
    set_lane(monkeypatch, tmp_path, "ordinary")
    world = empty_world()
    arm = plain("arm_auto_merge", pr_node_id=NODE)

    async def load_landing(key: str) -> tuple[str, int]:
        payload, version = await world.load_landing(key)
        stored = ModelPrLandingWorkflowRow.model_validate_json(payload)
        if member:
            noted = ModelPrLandingWindowMembership(
                window_number=1,
                dispatch_id="d-1",
                correlation_id=arm.correlation_id,
                head_sha=HEAD,
            )
            stored = stored.model_copy(update={"window": noted})
        return encode_row(stored), version

    async def pending(command_: Any, _state: object, *, load: Any) -> PendingAnswer:
        if await load(f"{REPO}#7") is None:
            return PendingAnswer(command=command_, refusal=DENIED)
        return await world.command_pending(command_)

    monkeypatch.setattr(handler_module, "is_command_pending", pending)
    handler = handler_module.HandlerPrLandingGithubEffect(
        world,
        gate_facts_factory=world.facts,
        window_setting=world.read_setting,
        load_landing=load_landing,
    )
    result = await handler.handle(arm)
    print("RESULT", result)
    assert len(world.merges) == (0 if member else 1)
