# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The window road of the writing part, against recording stand-ins (OMN-28609).

Every store case runs over an in-memory store. With ``WINDOW_SCRATCH_PG_DSN``
naming a scratch database that holds the two shipped tables, the same cases run
over the real Postgres form too.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg2
import pytest
from pydantic import SecretStr

from omnimarket.events.pr_landing.model_pr_landing_observation import landing_key
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.floor_fill_state_store_postgres import (
    PostgresFloorStateStore,
)
from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.models.pr_landing_window.model_pr_landing_window_admission import (
    ModelPrLandingWindowAdmission,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
    ModelPrLandingWindowStoredSetting,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_store_settings import (
    ModelFloorFillStoreSettings,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ModelStateRead,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    HandlerPrLandingGithubEffect,
    admission_refusal,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubFailed,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_github_effect.models.model_github_quota_reading import (
    ModelGithubQuotaReading,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_gate_facts import (
    EnumPrLandingFactState,
    ModelPrLandingGateFacts,
    ModelPrLandingLabPass,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    judgment_identity,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.write_authorization import (
    PendingAnswer,
    PendingRead,
)

REPO = "OmniNode-ai/omnimarket"
HEAD = "a" * 40
TIP = "b" * 40
COMMIT = "c" * 40
NODE = "PR_7"
ROW_KEY = f"landing_window|row|{REPO}"


def document(
    revision: int = 1, *, grant: bool = True, **grant_over: object
) -> ModelPrLandingWindowStoredSetting:
    """The stored ``landing_window`` with its one grant, as one read gives it."""
    fields: dict[str, object] = {
        "window_number": 1,
        "repository": REPO,
        "pr_number": 7,
        "pr_node_id": NODE,
        "head_sha": HEAD,
        "base_ref": "dev",
        "ticket": "OMN-1",
        "method": "SQUASH",
        "expires_at": datetime.now(UTC) + timedelta(hours=1),
        "issuer": "person",
        "reason": "one merge",
    }
    fields.update(grant_over)
    return ModelPrLandingWindowStoredSetting.model_validate(
        {
            "active": True,
            "store_connect_timeout_seconds": 5,
            "grant": fields if grant else None,
            "revision": revision,
        }
    )


#: A fixed far expiry: a grant dated from load time runs out in a slow run.
ACTIVE = document(expires_at=datetime(2100, 1, 1, tzinfo=UTC))
#: One judgment for each test: the command is bound to exactly it.
_JUDGED_AT: list[datetime] = []
JUDGED_ID = uuid4()


def judged_at() -> datetime:
    """When this test's judgment was made: taken at the first call."""
    if not _JUDGED_AT:
        _JUDGED_AT.append(datetime.now(UTC))
    return _JUDGED_AT[0]


def judgment(verdict: str = "admitted") -> ModelPrLandingGoalJudged:
    return ModelPrLandingGoalJudged.model_validate(
        {
            "correlation_id": JUDGED_ID,
            "repository": REPO,
            "pr_number": 7,
            "head_sha": HEAD,
            "verdict": verdict,
            "reason": "scripted",
            "observed_at": judged_at(),
        }
    )


PG_DSN = os.environ.get("WINDOW_SCRATCH_PG_DSN", "")
KINDS = ["memory", "postgres"] if PG_DSN else ["memory"]


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


class Crash(BaseException):
    """The process dies: nothing may handle it."""


class MemoryStore:
    """The store protocol in one process: every write is one step."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, int]] = {}
        self.workflow_version = 3
        self.lock = threading.Lock()

    def load(self, key: str) -> ModelStateRead:
        payload, version = self.rows.get(key, (None, 0))
        return ModelStateRead(payload=payload, version=version)

    def compare_and_set(
        self, key: str, expected_version: int, new_version: int, payload: str
    ) -> bool:
        with self.lock:
            if self.rows.get(key, (None, 0))[1] != expected_version:
                return False
            self.rows[key] = (payload, new_version)
            return True

    def claim_open(
        self,
        record_key: str,
        record_payload: str,
        key: str,
        expected_version: int,
        payload: str,
    ) -> str:
        with self.lock:
            if record_key in self.rows:
                return "duplicate"
            if self.rows.get(key, (None, 0))[1] != expected_version:
                return "lost"
            self.rows[key] = (payload, expected_version + 1)
            self.rows[record_key] = (record_payload, 1)
            return "won"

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
        if self.workflow_version != guard_version:
            return False
        return self.compare_and_set(
            key, expected_version, expected_version + 1, payload
        )

    # test controls
    def put(self, key: str, payload: str) -> None:
        self.rows[key] = (payload, self.rows.get(key, (None, 0))[1] + 1)

    def delete(self, key: str) -> None:
        self.rows.pop(key, None)

    def move_workflow_row(self) -> None:
        self.workflow_version += 1

    def reset_workflow_row(self) -> None:
        self.workflow_version = 3


class PgStore(PostgresFloorStateStore):
    """The real store over the scratch database, with the same test controls."""

    def __init__(self) -> None:
        super().__init__(
            ModelFloorFillStoreSettings(
                dsn=SecretStr(PG_DSN),
                schema_name="public",
                table_name="floor_fill_state",
                connect_timeout_seconds=5,
            )
        )
        self.run("TRUNCATE floor_fill_state, pr_landing_workflow_state")
        self.run(
            "INSERT INTO pr_landing_workflow_state "
            "(landing_key, tenant_id, state, in_flight, payload, version) "
            "VALUES (%s, '', '', FALSE, '{}'::jsonb, 3)",
            (landing_key(REPO, 7),),
        )

    def run(self, statement: str, args: tuple[object, ...] = ()) -> None:
        connection = psycopg2.connect(PG_DSN)
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(statement, args)
        finally:
            connection.close()

    def put(self, key: str, payload: str) -> None:
        version = self.load(key).version
        assert self.compare_and_set(key, version, version + 1, payload)

    def delete(self, key: str) -> None:
        self.run("DELETE FROM floor_fill_state WHERE scope = %s", (key,))

    def move_workflow_row(self) -> None:
        self.run("UPDATE pr_landing_workflow_state SET version = version + 1")

    def reset_workflow_row(self) -> None:
        self.run("UPDATE pr_landing_workflow_state SET version = 3")


@pytest.fixture(params=KINDS)
def store(request: pytest.FixtureRequest) -> Any:
    return MemoryStore() if request.param == "memory" else PgStore()


@dataclass
class World:
    """The source host, the projections and the lander, all scripted."""

    store: Any
    head: str = HEAD
    tip: str = TIP
    #: The base commit the pull request read names.
    base_oid: str = TIP
    title: str = "OMN-1 a change"
    draft: bool = False
    merge_state: str = "CLEAN"
    armed: object = None
    queued: bool = False
    answer: str = "merged"
    reads_merged: bool = False
    #: What the independent read says differently from the change as granted.
    read_back_over: dict[str, object] | None = None
    pending: bool = True
    goal: str = "admitted"
    proof_head: str | None = HEAD
    held: bool = False
    setting: ModelPrLandingWindowSetting | None = ACTIVE
    unreadable: bool = False
    on_facts: Callable[[], None] | None = None
    on_arm_look: Callable[[], None] | None = None

    def __post_init__(self) -> None:
        self.sent: list[ModelGithubHttpRequest] = []
        self.loader: Callable[[str], Any] | None = None
        self.pending_asks = 0

    # --- the source host ---

    @property
    def merges(self) -> list[ModelGithubHttpRequest]:
        return [r for r in self.sent if "mergePullRequest(" in json.dumps(r.body)]

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        await asyncio.sleep(0)
        text = json.dumps(request.body)
        body: dict[str, Any]
        if "mergePullRequest(" in text:
            if self.answer == "lost":
                raise OSError("no answer")
            if self.answer == "crash":
                raise Crash
            merge: dict[str, Any] = {
                "number": 8 if self.answer == "other_number" else 7,
                "merged": self.answer != "merged_false",
                "mergeCommit": {"oid": COMMIT},
            }
            if self.answer == "no_commit":
                merge["mergeCommit"] = None
            if self.answer == "bad_commit":
                merge["mergeCommit"] = {"oid": "abc"}
            body = {"data": {"mergePullRequest": {"pullRequest": merge}}}
            if self.answer == "no_data":
                body = {"data": None}
        elif "mergeStateStatus" in text:
            body = {"data": {"repository": self._repository()}}
        elif "/branches/" in request.path:
            body = {"commit": {"sha": self.tip}}
        elif request.method == "GET":
            body = {
                "number": 7,
                "merged": self.reads_merged,
                "head": {"sha": self.head},
                "merge_commit_sha": COMMIT if self.reads_merged else None,
                **(self.read_back_over or {}),
            }
        else:
            body = {}
        return ModelGithubHttpResponse(
            status=200,
            headers={
                "x-ratelimit-limit": "5000",
                "x-ratelimit-remaining": "4000",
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
                "number": 7,
                "headRefOid": self.head,
                "baseRefName": "dev",
                "baseRefOid": self.base_oid,
                "isDraft": self.draft,
                "title": self.title,
                "labels": {"nodes": []},
                "state": "OPEN",
                "merged": False,
                "autoMergeRequest": self.armed,
                "isInMergeQueue": self.queued,
                "isMergeQueueEnabled": False,
                "mergeStateStatus": self.merge_state,
            },
        }

    # --- the projections and the workflow row ---

    def facts(self, _config: object) -> Any:
        world = self

        class Reader:
            async def read(
                self,
                repository: str,
                pr_number: int,
                head_sha: str,
                read_at: datetime,
            ) -> ModelPrLandingGateFacts:
                if world.on_facts is not None:
                    hook, world.on_facts = world.on_facts, None
                    hook()
                passes: tuple[ModelPrLandingLabPass, ...] = ()
                if world.proof_head is not None:
                    passes = (
                        ModelPrLandingLabPass(
                            source="ledger_readback",
                            ref="proof-1",
                            head_sha=world.proof_head,
                            result="PASS",
                        ),
                    )
                holds: list[dict[str, str]] = []
                if world.held:
                    holds.append(
                        {
                            "hold_id": "h-1",
                            "pr": "omnimarket#7",
                            "raw_row": "HOLD | pr=omnimarket#7",
                        }
                    )
                return ModelPrLandingGateFacts.model_validate(
                    {
                        "repository": repository,
                        "pr_number": pr_number,
                        "head_sha": head_sha,
                        "read_at": read_at,
                        "holds_state": EnumPrLandingFactState.KNOWN,
                        "holds": holds,
                        "ledger_newest_projected_at": datetime.now(UTC),
                        "lab_state": EnumPrLandingFactState.KNOWN,
                        "lab_passes": passes,
                    }
                )

        return Reader()

    async def load_landing(self, key: str) -> tuple[str, int]:
        row = ModelPrLandingWorkflowRow(
            landing_key=key,
            repository=REPO,
            pr_number=7,
            updated_at=datetime.now(UTC),
            goal=judgment(self.goal),
        )
        return row.model_dump_json(), 3

    async def command_pending(
        self, command_: ModelPrLandingGithubRequest, *_: object
    ) -> PendingAnswer:
        """The gate's two reads over ``loader``; ownership is scripted."""
        if not self.pending:
            return PendingAnswer(command=command_, refusal="mutation_not_authorized")
        key = f"{REPO}#7"

        async def read() -> PendingRead:
            payload, version = await (self.loader or self.load_landing)(key)
            row = ModelPrLandingWorkflowRow.model_validate_json(payload)
            return PendingRead(key=key, version=version, row=row)

        first = await read()
        self.pending_asks += 1
        if self.on_arm_look is not None and self.pending_asks == 2:
            self.on_arm_look()
        return PendingAnswer(
            command=command_,
            first=first,
            read_again=read,
            still_owns=lambda _row: True,
        )

    def read_setting(self) -> ModelPrLandingWindowSetting | None:
        if self.unreadable:
            raise ValueError("the stored record is malformed")
        return self.setting

    def handler(self) -> HandlerPrLandingGithubEffect:
        return HandlerPrLandingGithubEffect(
            self,
            gate_facts_factory=self.facts,
            command_pending=self.command_pending,
            window_setting=self.read_setting,
            window_store=lambda _setting: self.store,
            load_landing=self.load_landing,
        )


def command(**over: object) -> ModelPrLandingGithubRequest:
    fields: dict[str, object] = {
        "correlation_id": uuid4(),
        "operation": "arm_auto_merge",
        "mode": "enforce",
        "repository": REPO,
        "pr_number": 7,
        "head_sha": HEAD,
        "pr_node_id": NODE,
        "window_number": 1,
        "dispatch_id": "d-1",
        "grant_revision": 1,
        "goal_binding": {
            "generation": 1,
            "judgment_id": judgment_identity(judgment()),
            "repository": REPO,
            "pr_number": over.get("pr_number", 7),
            "head_sha": HEAD,
        },
    }
    fields.update(over)
    return ModelPrLandingGithubRequest.model_validate(fields)


def plain(operation: str, **extra: object) -> ModelPrLandingGithubRequest:
    if operation not in ("arm_auto_merge", "enqueue"):
        extra = {"goal_binding": None, **extra}
    return command(
        operation=operation,
        window_number=None,
        dispatch_id=None,
        grant_revision=None,
        **{"pr_node_id": None, **extra},
    )


def mismatch(result: object) -> str:
    """A refusal of a change the window row is not open for has its own reason."""
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.reason.value == "window_not_this_change", result
    assert (result.http_status, result.quota, result.pr_state) == (None, None, None)
    return result.detail


def open_window(store: Any, node: str = NODE, number: int = 1) -> None:
    """The open window row, as the orchestrator makes it from the grant."""
    store.put(
        ROW_KEY,
        ModelPrLandingWindowRow.model_validate(
            {
                "window_number": number,
                "state": "open",
                "repository": REPO,
                "pr_node_id": node,
            }
        ).model_dump_json(),
    )


RECORD_KEY = f"landing_window|dispatch|{REPO}|1"


def row(store: Any) -> ModelPrLandingWindowRow:
    return ModelPrLandingWindowRow.model_validate_json(store.load(ROW_KEY).payload)


def refusal(result: object) -> str:
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.reason.value == "window_refused", result
    return result.detail


# --- AC2: one squash, every other write refused --------------------------------


async def test_window_refuses_every_other_mutation_one_squash(store: Any) -> None:
    open_window(store)
    world = World(store)
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(world.merges) == 1
    assert "mergeCommit { oid }" in json.dumps(world.merges[0].body)
    assert world.merges[0].body["variables"] == {
        "id": NODE,
        "method": "SQUASH",
        "head": HEAD,
    }
    assert (row(store).state.value, row(store).merge_commit_sha) == (
        "reconciled",
        COMMIT,
    )


OTHER_WRITES = [
    ("arm_auto_merge", {"pr_node_id": NODE}),
    ("enqueue", {"pr_node_id": NODE}),
    ("disarm", {"pr_node_id": NODE, "armed_method": "auto_merge"}),
    ("update_branch", {}),
    ("rerun_runs", {"run_ids": (5,)}),
    ("rerun_check_copy", {"run_ids": (5,)}),
    ("rerun_cancelled_job", {"job_id": 5}),
    ("rerun_summary_job", {"job_id": 5}),
    ("close", {"comment_body": "x"}),
    ("comment", {"comment_body": "x"}),
    ("retarget", {"new_base": "main"}),
]


@pytest.mark.parametrize(("operation", "extra"), OTHER_WRITES)
async def test_window_refuses_every_other_mutation_without_window_number(
    operation: str, extra: dict[str, object]
) -> None:
    world = World(MemoryStore())
    result = await world.handler().handle(plain(operation, **extra))
    assert refusal(result) == "write_outside_window"
    assert world.sent == []


async def test_window_refuses_every_other_mutation_unreadable_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = World(MemoryStore())

    def broken() -> None:
        raise RuntimeError("the store did not answer")

    monkeypatch.setattr(world, "read_setting", broken)
    result = await world.handler().handle(plain("comment", comment_body="x"))
    assert refusal(result) == "setting_unreadable"
    assert world.sent == []


@pytest.mark.parametrize("setting", [None, "inactive"])
async def test_window_refuses_every_other_mutation_only_while_set(
    setting: str | None,
) -> None:
    world = World(MemoryStore())
    world.setting = None
    if setting:
        world.setting = ACTIVE.model_copy(update={"active": False})
    result = await world.handler().handle(plain("comment", comment_body="x"))
    assert isinstance(result, ModelPrLandingGithubCompleted)
    assert len(world.sent) == 1


@pytest.mark.parametrize(
    ("operation", "extra"),
    [("rerun_runs", {"run_ids": (5, 6)}), ("close", {"comment_body": "x"})],
)
async def test_window_refuses_every_other_mutation_switched_on_between_writes(
    operation: str, extra: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(MemoryStore())
    world.setting = None
    inner = world.send

    async def switch_on_after_first(
        request: ModelGithubHttpRequest,
    ) -> ModelGithubHttpResponse:
        response = await inner(request)
        world.setting = ACTIVE
        return response

    monkeypatch.setattr(world, "send", switch_on_after_first)
    result = await world.handler().handle(plain(operation, **extra))
    assert refusal(result) == "write_outside_window"
    assert len(world.sent) == 1


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"armed": {"mergeMethod": "SQUASH"}}, "armed"),
        ({"armed": "yes"}, "armed_state_unreadable"),
        ({"armed": {}}, "armed_state_unreadable"),
        ({"queued": True}, "queued"),
        ({"merge_state": "UNSTABLE"}, "not_clean"),
        ({"draft": True}, "is_draft"),
    ],
)
async def test_window_refuses_every_other_mutation_of_an_unfit_change(
    over: dict[str, Any], reason: str
) -> None:
    store = MemoryStore()
    open_window(store)
    world = World(store, **over)
    assert refusal(await world.handler().handle(command())) == reason
    assert world.merges == []
    assert row(store).state.value == "unsent"


async def test_window_refuses_every_other_mutation_window_setting_withdrawn() -> None:
    store = MemoryStore()
    open_window(store)
    world = World(store, setting=None)
    assert refusal(await world.handler().handle(command())) == "write_outside_window"
    assert world.sent == []
    assert row(store).state.value == "open"


# --- AC3: a change before the send ---------------------------------------------


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"tip": "d" * 40}, "mismatch_base_sha"),
        ({"base_oid": "d" * 40}, "mismatch_base_sha"),
        ({"head": "d" * 40}, "mismatch_head_sha"),
        ({"title": "OMN-2 a change"}, "mismatch_ticket"),
        ({"pending": False}, "admission_changed"),
        ({"held": True}, "gate_refused"),
        ({"proof_head": HEAD[:12]}, "proof_missing"),
        ({"proof_head": None}, "proof_missing"),
    ],
)
async def test_target_or_admission_changes_before_send(
    store: Any, over: dict[str, Any], reason: str
) -> None:
    open_window(store)
    world = World(store, **over)
    assert refusal(await world.handler().handle(command())) == reason
    assert world.merges == []
    assert (row(store).state.value, row(store).reason) == ("unsent", reason)


async def test_target_or_admission_changes_before_send_goal_not_positive(
    store: Any,
) -> None:
    """All else passes; the withheld goal refuses by its own name."""
    open_window(store)
    world = World(store, goal="held")
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubFailed), result
    assert result.detail.startswith("goal_"), result
    assert world.merges == []
    assert row(store).state.value == "unsent"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("withdrawn", "grant_changed"),
        ("restored", "grant_changed"),
        ("rewritten_same_words", "grant_changed"),
        ("other_words_same_revision", "admission_changed"),
        ("unreadable", "setting_unreadable"),
        ("setting", "write_outside_window"),
        ("workflow_row", "mark_lost"),
    ],
)
async def test_target_or_admission_changes_before_send_during_the_reads(
    store: Any, change: str, reason: str
) -> None:
    open_window(store)
    world = World(store)

    def apply() -> None:
        if change == "withdrawn":
            world.setting = document(2, grant=False)
        elif change == "restored":
            world.setting = document(3)
        elif change == "rewritten_same_words":
            world.setting = document(2)
        elif change == "other_words_same_revision":
            world.setting = document(1, reason="another reason")
        elif change == "unreadable":
            world.unreadable = True
        elif change == "setting":
            world.setting = None
        else:
            store.move_workflow_row()

    world.on_facts = apply
    assert refusal(await world.handler().handle(command())) == reason
    assert world.merges == []
    assert row(store).state.value == "unsent"


async def test_target_or_admission_changes_before_send_grant_expires_during_the_reads(
    store: Any,
) -> None:
    """Found by the look after the mark: nothing is sent and the row ends unsent."""
    open_window(store)
    world = World(
        store, setting=document(expires_at=datetime.now(UTC) + timedelta(seconds=1))
    )
    world.on_facts = lambda: time.sleep(1.1)
    assert refusal(await world.handler().handle(command())) == "expired_grant"
    assert world.merges == []
    assert (row(store).state.value, row(store).reason) == ("unsent", "expired_grant")


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"pr_number": 8}, "mismatch_pr_number"),
        ({"window_number": 2}, "mismatch_window_number"),
        ({"expires_at": datetime.now(UTC) - timedelta(seconds=1)}, "expired_grant"),
    ],
)
async def test_target_or_admission_changes_before_send_bad_grant(
    over: dict[str, object], reason: str
) -> None:
    """Judged before the claim: no record is made and the window stays open."""
    store = MemoryStore()
    open_window(store)
    world = World(store, setting=document(**over))
    assert refusal(await world.handler().handle(command())) == reason
    assert world.merges == []
    assert store.load(RECORD_KEY).payload is None
    assert row(store).state.value == "open"


async def test_target_or_admission_changes_before_send_base_tip_moves_during_the_reads(
    store: Any,
) -> None:
    open_window(store)
    world = World(store)

    def on_facts() -> None:
        world.tip = "c" * 40

    world.on_facts = on_facts
    result = await world.handler().handle(command())
    assert refusal(result) == "mismatch_base_sha"
    assert world.merges == []
    assert row(store).state.value == "unsent"


@pytest.mark.parametrize(
    ("over", "gate"),
    [
        ({"goal_verdict": "goal_held"}, "goal_verdict"),
        ({"goal_verdict": None}, "goal_verdict"),
        ({"holds": ("h-1",)}, "holds"),
        ({"mode": "dry_run"}, "mode"),
        ({"kill_switch": True}, "kill_switch"),
        ({"dispatch_pending": False}, "dispatch_pending"),
        ({"proof_head_sha": ""}, "proof_head_sha"),
    ],
)
def test_target_or_admission_changes_before_send_each_gate_by_name(
    over: dict[str, object], gate: str
) -> None:
    facts: dict[str, object] = {
        "head_sha": HEAD,
        "base_ref": "dev",
        "base_sha": TIP,
        "dispatch_pending": True,
        "goal_verdict": "admitted",
        "holds": (),
        "kill_switch": False,
        "mode": "enforce",
        "proof_head_sha": HEAD,
    }
    assert (
        admission_refusal(ModelPrLandingWindowAdmission.model_validate(facts)) is None
    )
    facts.update(over)
    refused = admission_refusal(ModelPrLandingWindowAdmission.model_validate(facts))
    assert refused is not None
    assert refused[1] == gate


async def test_target_or_admission_changes_before_send_grant_replaced_during_the_reads_takes_no_mark(
    store: Any,
) -> None:
    open_window(store)
    world = World(store)
    marks: list[int] = []
    inner = store.compare_and_set_guarded

    def guarded(*args: Any, **kwargs: Any) -> bool:
        marks.append(1)
        return inner(*args, **kwargs)

    store.compare_and_set_guarded = guarded

    def replace_grant() -> None:
        world.setting = document(2, issuer="another person")

    world.on_facts = replace_grant
    result = await world.handler().handle(command())
    assert refusal(result) == "grant_changed"
    assert marks == []
    assert world.merges == []


# --- AC4: used up in one step --------------------------------------------------


async def test_grant_survives_race_crash_and_replay_two_workers(store: Any) -> None:
    open_window(store)
    world = World(store)
    both = await asyncio.gather(
        world.handler().handle(command()), world.handler().handle(command())
    )
    assert len(world.merges) == 1
    lost = [r for r in both if isinstance(r, ModelPrLandingGithubFailed)]
    assert [refusal(r) for r in lost] == ["not_mine"]
    assert refusal(await world.handler().handle(command())) == "not_mine"
    # The number is spent by the dispatch that claimed it, of whatever identity.
    assert (
        refusal(await world.handler().handle(command(dispatch_id="d-2"))) == "not_mine"
    )
    assert len(world.merges) == 1


async def test_grant_survives_race_crash_and_replay_other_change_first(
    store: Any,
) -> None:
    open_window(store)
    world = World(store)
    before = store.load(ROW_KEY)
    other = command(pr_number=8, pr_node_id="PR_8", dispatch_id="d-8")
    assert mismatch(await world.handler().handle(other)) == "not_the_windows_change"
    assert store.load(ROW_KEY) == before
    assert store.load(RECORD_KEY).payload is None
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(world.merges) == 1


@pytest.mark.parametrize(
    "over",
    [
        {"grant_revision": 2},
        {"pr_number": 8},
        {"head_sha": "b" * 40, "goal_binding": None},
    ],
    ids=["revision", "number", "head"],
)
async def test_grant_survives_race_crash_and_replay_misfit_command_leaves_window_open(
    store: Any, over: dict[str, object]
) -> None:
    open_window(store)
    world = World(store)
    before = store.load(ROW_KEY)
    assert refusal(await world.handler().handle(command(**over))).startswith(
        ("mismatch_", "grant_changed")
    )
    assert store.load(ROW_KEY) == before
    assert world.merges == []
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(world.merges) == 1


async def test_grant_survives_race_crash_and_replay_row_of_another_number(
    store: Any,
) -> None:
    open_window(store, number=2)
    before = store.load(ROW_KEY)
    world = World(store)
    assert mismatch(await world.handler().handle(command())) == "not_the_windows_change"
    assert store.load(ROW_KEY) == before
    assert store.load(RECORD_KEY).payload is None
    assert world.merges == []


async def test_grant_survives_race_crash_and_replay_unreadable_binding(
    store: Any,
) -> None:
    """No row, a broken row or another change's: no record, and the right command works."""
    world = World(store)
    assert mismatch(await world.handler().handle(command())) == "binding_unreadable"
    store.put(ROW_KEY, "{}")
    assert mismatch(await world.handler().handle(command())) == "binding_unreadable"
    open_window(store, node="PR_8")
    assert mismatch(await world.handler().handle(command())) == "not_the_windows_change"
    assert store.load(RECORD_KEY).payload is None
    open_window(store)
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(world.merges) == 1


@pytest.mark.parametrize(
    "answer",
    ["lost", "no_commit", "bad_commit", "merged_false", "other_number", "no_data"],
)
async def test_grant_survives_race_crash_and_replay_unclear_answer(
    store: Any, answer: str
) -> None:
    open_window(store)
    world = World(store, answer=answer)
    assert refusal(await world.handler().handle(command())) == "outcome_uncertain"
    assert row(store).state.value == "uncertain"
    assert refusal(await world.handler().handle(command())) == "not_mine"
    assert len(world.merges) == 1


async def test_grant_survives_race_crash_and_replay_read_back(store: Any) -> None:
    """A lost answer and an independent read that shows the merge with its commit."""
    open_window(store)
    world = World(store, answer="lost", reads_merged=True)
    result = await world.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert row(store).merge_commit_sha == COMMIT
    assert len(world.merges) == 1


@pytest.mark.parametrize(
    ("read_back_over", "confirmed"),
    [
        ({}, True),
        ({"head": {"sha": "d" * 40}}, False),
        ({"head": None}, False),
        ({"number": 8}, False),
        ({"merged": False}, False),
        ({"merge_commit_sha": "abc"}, False),
        ({"merge_commit_sha": None}, False),
    ],
    ids=[
        "as_granted",
        "another_head",
        "no_head",
        "another_number",
        "not_merged",
        "short_commit",
        "no_commit",
    ],
)
async def test_grant_survives_race_crash_and_replay_read_back_must_match(
    store: Any, read_back_over: dict[str, object], confirmed: bool
) -> None:
    """One request, one independent read: only the granted change confirms."""
    open_window(store)
    world = World(
        store, answer="lost", reads_merged=True, read_back_over=read_back_over
    )
    result = await world.handler().handle(command())
    assert [r.body["variables"]["head"] for r in world.merges] == [HEAD]
    assert world.sent[-1].method == "GET"
    assert world.sent[-1].path == f"/repos/{REPO}/pulls/7"
    if confirmed:
        assert isinstance(result, ModelPrLandingGithubCompleted), result
        assert (row(store).state.value, row(store).merge_commit_sha) == (
            "reconciled",
            COMMIT,
        )
    else:
        assert refusal(result) == "outcome_uncertain"
        assert result.head_sha == HEAD
        assert (row(store).state.value, row(store).merge_commit_sha) == (
            "uncertain",
            None,
        )
    assert refusal(await world.handler().handle(command())) == "not_mine"
    assert len(world.merges) == 1


@pytest.mark.parametrize(
    ("where", "state"), [("reads", "consumed"), ("send", "may_be_sent")]
)
async def test_grant_survives_race_crash_and_replay_crash(
    store: Any, where: str, state: str
) -> None:
    open_window(store)
    world = World(store)

    def die() -> None:
        raise Crash

    if where == "reads":
        world.on_facts = die
    else:
        world.answer = "crash"
    with pytest.raises(Crash):
        await world.handler().handle(command())
    assert row(store).state.value == state
    sent = len(world.merges)
    world.answer = "merged"
    assert refusal(await world.handler().handle(command())) == "not_mine"
    assert len(world.merges) == sent


async def test_grant_survives_race_crash_and_replay_quota(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A floor met after the policy read is known unsent, not uncertain."""
    open_window(store)
    world = World(store)
    handler = world.handler()
    reading = ModelGithubQuotaReading(
        identity="t",
        resource="graphql",
        limit=5000,
        remaining=1,
        used=4999,
        reset=4_000_000_000,
    )

    def floor_after_reads() -> None:
        monkeypatch.setattr(handler, "floor_refusal", lambda *_: reading)

    world.on_facts = floor_after_reads
    result = await handler.handle(command())
    assert isinstance(result, ModelPrLandingGithubFailed)
    assert world.merges == []
    assert row(store).state.value == "unsent"


def test_grant_survives_race_crash_and_replay_window_fields_stay_off_the_wire() -> None:
    dumped = plain("comment", comment_body="x").model_dump(mode="json")
    assert "window_number" not in dumped
    assert "dispatch_id" not in dumped
    assert "grant_revision" not in dumped
    with pytest.raises(ValueError, match="set together"):
        command(dispatch_id=None)
    with pytest.raises(ValueError, match="one squash"):
        command(merge_method="MERGE")


async def test_grant_survives_race_crash_and_replay_stale_recovery(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both winning orders of a workflow-row writer against the may-be-sent mark."""
    open_window(store)
    world = World(store)
    world.on_facts = store.move_workflow_row
    assert refusal(await world.handler().handle(command())) == "mark_lost"
    assert world.merges == []

    open_window(store)
    later = World(store)
    store.delete(RECORD_KEY)
    inner = later.send

    async def recover_after_mark(
        request: ModelGithubHttpRequest,
    ) -> ModelGithubHttpResponse:
        if "mergePullRequest(" in json.dumps(request.body):
            store.move_workflow_row()
        return await inner(request)

    monkeypatch.setattr(later, "send", recover_after_mark)
    store.reset_workflow_row()
    result = await later.handler().handle(command())
    assert isinstance(result, ModelPrLandingGithubCompleted), result
    assert len(later.merges) == 1
    assert row(store).state.value == "reconciled"


def test_grant_survives_race_crash_and_replay_claim_is_one_step(
    store: Any,
) -> None:
    """Two threads on one number: one claims, one is a duplicate, one record."""
    open_window(store)
    version = store.load(ROW_KEY).version
    taken = row(store).model_copy(update={"execution_id": "x"}).model_dump_json()
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def act(name: str) -> None:
        barrier.wait()
        outcomes.append(
            store.claim_open(
                "landing_window|dispatch|r|1",
                json.dumps({"outcome": "holds", "who": name}),
                ROW_KEY,
                version,
                taken,
            )
        )

    threads = [threading.Thread(target=act, args=(n,)) for n in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == ["duplicate", "won"]
    assert store.load(ROW_KEY).version == version + 1
    record = json.loads(store.load("landing_window|dispatch|r|1").payload)
    assert record["outcome"] == "holds"


def test_grant_survives_race_crash_and_replay_lost_claim_keeps_no_record(
    store: Any,
) -> None:
    """A stale expected version gives "lost": no row changes and no record stays."""
    open_window(store)
    before = store.load(ROW_KEY)
    lost = store.claim_open(
        RECORD_KEY, '{"outcome": "holds"}', ROW_KEY, before.version - 1, "{}"
    )
    assert lost == "lost"
    assert store.load(ROW_KEY) == before
    assert store.load(RECORD_KEY).payload is None


class _StandInCursor:
    """Every insert lands; every update finds no row."""

    def __init__(self) -> None:
        self.rowcount = -1
        self.statements = 0

    def __enter__(self) -> _StandInCursor:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, *_: object) -> None:
        self.statements += 1
        self.rowcount = 1 if self.statements == 1 else 0


class _StandInConnection:
    def __init__(self) -> None:
        self.autocommit = True
        self.rolled_back = False
        self.committed = False

    def __enter__(self) -> _StandInConnection:
        return self

    def __exit__(self, failed: object, *_: object) -> None:
        self.committed = failed is None and not self.rolled_back

    def cursor(self) -> _StandInCursor:
        return _StandInCursor()

    def rollback(self) -> None:
        self.rolled_back = True

    def close(self) -> None:
        return None


def test_grant_survives_race_crash_and_replay_lost_claim_without_a_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real store on a stand-in connection that answers rowcount 0 to the row."""
    real = PostgresFloorStateStore(
        ModelFloorFillStoreSettings(
            dsn=SecretStr("unused"),
            schema_name="public",
            table_name="floor_fill_state",
            connect_timeout_seconds=5,
        )
    )
    connection = _StandInConnection()
    monkeypatch.setattr(real, "_connect", lambda: connection)
    assert real.claim_open("record", "{}", "row", 4, "{}") == "lost"
    assert connection.rolled_back
    assert not connection.committed


def test_grant_survives_race_crash_and_replay_guard_holds_the_row() -> None:
    """Real Postgres only: an uncommitted writer of the workflow row is waited for."""
    if not PG_DSN:
        assert KINDS == ["memory"]
        return
    store = PgStore()
    open_window(store)
    version = store.load(ROW_KEY).version
    writer = psycopg2.connect(PG_DSN)
    answers: list[bool] = []
    try:
        with writer.cursor() as cursor:
            cursor.execute("UPDATE pr_landing_workflow_state SET version = version + 1")
        mark = threading.Thread(
            target=lambda: answers.append(
                store.compare_and_set_guarded(
                    ROW_KEY,
                    version,
                    "{}",
                    guard_table="pr_landing_workflow_state",
                    guard_key_column="landing_key",
                    guard_key=landing_key(REPO, 7),
                    guard_version=3,
                )
            )
        )
        mark.start()
        mark.join(timeout=1.0)
        assert mark.is_alive(), "the mark must wait for the writer"
        writer.commit()
        mark.join(timeout=10.0)
    finally:
        writer.close()
    assert answers == [False]
    assert store.load(ROW_KEY).version == version
