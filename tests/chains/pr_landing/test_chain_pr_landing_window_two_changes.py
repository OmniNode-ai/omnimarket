# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two ready changes with one head under a one-change landing window (OMN-28609).

The real orchestrator runs through the dispatch callback the runtime builds for
its contract, the real writing part takes every command it publishes, and both
keep their rows in a private PostgreSQL server. Each message crosses as JSON and
is read back through its contract class. The stand-ins are at the wire: the
source host, the stored window document, the ledger gate facts and the goal
judgment. A change is credited only when a separate read of the source host
agrees with the writing part's record on head and merge commit.

The numbers and heads are invented. A missing PostgreSQL server tool fails the
tests as not judged.

Two names in the expected record are the product's own.

A confirmed merge leaves the window row ``reconciled``: ``window_step`` takes a
row that may have been sent, on a merged answer, to that state. ``closed`` is
a later state, reached only by a close event.

A base that moved after the send mark has one of two reasons. When the pull
request read still names the old base commit, the branch read disagrees with it
and the reason is ``mismatch_base_sha``. When the pull request read follows the
branch, both agree, and the pending check refuses first: the workflow row holds
the base commit of its dispatch, and a command is pending only while the fresh
read names that same commit (``holds_mutation``). The reason is then
``dispatch_not_pending``.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import psycopg2
import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import SecretStr

from omnimarket.events.pr_landing.model_pr_landing_observation import landing_key
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.handlers.floor_fill_state_store_postgres import (
    PostgresFloorStateStore,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_event import (
    EnumPrLandingWindowEvent,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowStoredSetting,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_store_settings import (
    ModelFloorFillStoreSettings,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.handler_pr_landing_github import (
    HandlerPrLandingGithubEffect,
    window_step,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubCompleted,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers.handler_pr_landing_orchestrator import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGoalJudgedIngress,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    CONTRACT_PATH,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    HandlerPrLandingGoalBinding,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)
from tests.chains.pr_landing.goal_binding_cases import Cluster, cluster
from tests.chains.pr_landing.goal_binding_replay import _Bus, _model_ref, _SettingStore
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    passing_gate_facts,
    prompt,
)

pytestmark = pytest.mark.integration

REPO = "OmniNode-ai/omnimarket"
FIRST, SECOND = 41, 42
HEAD = "d4" * 20
TIP = "e5" * 20
COMMIT = "f6" * 20
ANOTHER = "97" * 20
TICKET = "OMN-19829"
ROW_KEY = f"landing_window|row|{REPO}"

# The column shape of the shipped floor_fill_state table of omnibase_infra.
WINDOW_DDL = """
CREATE TABLE public.floor_fill_state (
    scope TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, state TEXT NOT NULL,
    in_flight BOOLEAN NOT NULL DEFAULT FALSE, payload JSONB NOT NULL,
    version INTEGER NOT NULL DEFAULT 0, pending_emissions JSONB,
    publish_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

#: GitHub's own answer to the pull request read, as recorded.
RECORDED_PULL: dict[str, Any] = json.loads(
    (
        Path(__file__).parents[2] / "fixtures/pr_landing/github/read_pr_state_200.json"
    ).read_text(encoding="utf-8")
)["exchanges"][0]["response"]["body"]


def node_of(number: int) -> str:
    return f"PR_{number}"


class Stopped(BaseException):
    """The writing part's process ends: nothing may handle it."""


class Source:
    """The source host: two open changes with one head, every request recorded."""

    def __init__(self) -> None:
        self.tip = TIP
        #: The base commit a pull request read names; None follows the branch.
        self.pull_base: str | None = None
        #: "answered", "lost" (it took effect) or "lost_open" (it did not).
        self.answer = "answered"
        self.commits: dict[int, str] = {}
        self.sent: list[ModelGithubHttpRequest] = []

    def squashes(self, number: int) -> int:
        return sum(
            1
            for r in self.sent
            if "mergePullRequest(" in json.dumps(r.body)
            and f'"{node_of(number)}"' in json.dumps(r.body)
        )

    @property
    def other_writes(self) -> list[ModelGithubHttpRequest]:
        found = []
        for request in self.sent:
            body = json.dumps(request.body)
            query = str((request.body or {}).get("query", "")).lstrip()
            if request.method == "GET" or query.startswith("query"):
                continue
            if "mergePullRequest(" in body and f'"{HEAD}"' in body:
                continue
            found.append(request)
        return found

    def pull(self, number: int) -> dict[str, Any]:
        """The recorded pull request answer, with what this change differs in."""
        answered: dict[str, Any] = dict(RECORDED_PULL)
        answered.update(
            number=number,
            node_id=node_of(number),
            title=f"feat({TICKET}): a change",
            state="closed" if number in self.commits else "open",
            merged=number in self.commits,
            merge_commit_sha=self.commits.get(number),
            auto_merge=None,
            mergeable_state="clean",
            head={"sha": HEAD, "ref": f"change-{number}"},
            base={"ref": "dev", "sha": self.pull_base or self.tip},
        )
        return answered

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        text = json.dumps(request.body)
        body: Any = {}
        if "mergePullRequest(" in text:
            (number,) = [n for n in (FIRST, SECOND) if f'"{node_of(n)}"' in text]
            if self.answer == "lost_open":
                raise OSError("no answer")
            self.commits[number] = COMMIT
            if self.answer == "lost":
                raise OSError("no answer")
            pull = {
                "number": number,
                "merged": True,
                "mergeCommit": {"oid": COMMIT},
            }
            body = {"data": {"mergePullRequest": {"pullRequest": pull}}}
        elif "mergeStateStatus" in text:
            variables = (request.body or {})["variables"]
            number = next(v for v in variables.values() if v in (FIRST, SECOND))
            body = {
                "data": {
                    "repository": {
                        "autoMergeAllowed": True,
                        "pullRequest": {
                            "id": node_of(number),
                            "number": number,
                            "headRefOid": HEAD,
                            "baseRefName": "dev",
                            "baseRefOid": self.pull_base or self.tip,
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
                }
            }
        elif "/check-runs" in request.path:
            body = {
                "total_count": 1,
                "check_runs": [
                    {
                        "id": 1,
                        "name": "CI",
                        "head_sha": HEAD,
                        "status": "completed",
                        "conclusion": "success",
                        "started_at": "2026-01-01T00:00:00Z",
                        "completed_at": "2026-01-01T00:01:00Z",
                        "details_url": "https://example.invalid/runs/1/job/1",
                        "app": {"slug": "github-actions"},
                        "check_suite": {"id": 1},
                    }
                ],
            }
        elif "/rules/" in request.path:
            body = {"value": []}
        elif "/branches/" in request.path:
            body = {"commit": {"sha": self.tip}, "protection": {}}
        elif "/pulls/" in request.path:
            body = self.pull(int(request.path.split("/pulls/")[1].split("/")[0]))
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


def document(number: int) -> ModelPrLandingWindowStoredSetting:
    return ModelPrLandingWindowStoredSetting.model_validate(
        {
            "active": True,
            "store_connect_timeout_seconds": 5,
            "revision": 1,
            "grant": {
                "window_number": 1,
                "repository": REPO,
                "pr_number": number,
                "pr_node_id": node_of(number),
                "head_sha": HEAD,
                "base_ref": "dev",
                "ticket": TICKET,
                "method": "SQUASH",
                "expires_at": datetime.now(UTC) + timedelta(hours=1),
                "issuer": "person",
                "reason": "one merge",
            },
        }
    )


class World:
    """The rows in one private database, both parts, and the messages between them."""

    def __init__(self, dsn: str, granted: int = FIRST) -> None:
        self.dsn = dsn
        self.source = Source()
        self.setting = document(granted)
        self.ahead = 0.0
        self.after_claim: Callable[[], None] | None = None
        self.after_mark: Callable[[], None] | None = None
        self.times = 1
        self.bus = _Bus()
        self.read = 0
        self.writes: list[ModelPrLandingGithubRequest] = []
        self.answers: list[ModelPrLandingGithubCompleted | Any] = []
        self.sql(WINDOW_DDL)
        self._wire()

    # --- the database ---

    def sql(self, statement: str, *args: object) -> list[tuple[Any, ...]]:
        connection = psycopg2.connect(self.dsn)
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(statement, args or None)
                return cursor.fetchall() if cursor.description else []
        finally:
            connection.close()

    def store(self, _setting: object = None) -> PostgresFloorStateStore:
        world = self

        class Store(PostgresFloorStateStore):
            def claim_open(self, *args: Any, **kwargs: Any) -> Any:
                outcome = super().claim_open(*args, **kwargs)
                if outcome == "won" and world.after_claim is not None:
                    hook, world.after_claim = world.after_claim, None
                    hook()
                return outcome

            def compare_and_set_guarded(self, *args: Any, **kwargs: Any) -> bool:
                landed = super().compare_and_set_guarded(*args, **kwargs)
                if landed and world.after_mark is not None:
                    hook, world.after_mark = world.after_mark, None
                    hook()
                return landed

        return Store(
            ModelFloorFillStoreSettings(
                dsn=SecretStr(self.dsn),
                schema_name="public",
                table_name="floor_fill_state",
                connect_timeout_seconds=5,
            )
        )

    def stored_row(self, number: int) -> Any:
        ((payload,),) = self.sql(
            "SELECT payload::text FROM pr_landing_workflow_state "
            "WHERE landing_key = %s",
            landing_key(REPO, number),
        )
        return decode_row(payload)

    def outcome(self, number: int) -> str | None:
        member = self.stored_row(number).window
        return None if member is None else member.outcome

    def window_row(self) -> ModelPrLandingWindowRow | None:
        payload = self.store().load(ROW_KEY).payload
        if payload is None:
            return None
        return ModelPrLandingWindowRow.model_validate_json(payload)

    # --- the two parts ---

    def _wire(self) -> None:
        from omnibase_infra.runtime.auto_wiring import handler_wiring

        contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
        handler = HandlerPrLandingOrchestrator(
            gate_facts=passing_gate_facts(),
            window_setting=lambda: self.setting,
            window_store=self.store,
            goal_binding_switch=HandlerPrLandingGoalBinding(
                store=_SettingStore(True), environ={}
            ),
        )
        topics = {
            str(row["event_type"]): str(row["topic"])
            for row in contract["published_events"]
        }
        self.callbacks = {
            route["event_model"][
                "name"
            ]: handler_wiring._make_stateful_dispatch_callback(
                handler,
                _model_ref(route["event_model"]),
                contract["state_io"],
                event_bus=self.bus,
                output_topic_map=topics,
            )
            for route in contract["handler_routing"]["handlers"]
        }

    async def deliver(self, model: str, wire: str) -> None:
        payload = json.loads(wire)
        envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
            envelope_id=uuid4(),
            correlation_id=payload.get("correlation_id") or uuid4(),
            payload=payload,
        )
        for _ in range(self.times):
            await self.callbacks[model](envelope)

    async def load_landing(self, key: str) -> tuple[str, int] | None:
        found = self.sql(
            "SELECT payload::text, version FROM pr_landing_workflow_state "
            "WHERE landing_key = %s",
            key,
        )
        return (found[0][0], found[0][1]) if found else None

    async def run_writer(self, command: ModelPrLandingGithubRequest) -> None:
        """One command through the writing part; its answer back over JSON."""
        wire = command.model_dump_json()
        effect = HandlerPrLandingGithubEffect(
            self.source,
            gate_facts_factory=lambda _config: passing_gate_facts(),
            window_setting=lambda: self.setting,
            window_store=self.store,
            load_landing=self.load_landing,
            clock=lambda: time.time() + self.ahead,
        )
        for _ in range(self.times):
            result = await effect.handle(
                ModelPrLandingGithubRequest.model_validate_json(wire)
            )
            self.answers.append(result)
            kind = (
                "Completed"
                if isinstance(result, ModelPrLandingGithubCompleted)
                else "Failed"
            )
            await self.deliver(
                f"ModelPrLandingGithub{kind}Ingress",
                result.model_dump_json(exclude_unset=True),
            )

    def _new_commands(self) -> list[ModelPrLandingGithubRequest]:
        fresh = self.bus.published[self.read :]
        self.read = len(self.bus.published)
        return [
            ModelPrLandingGithubRequest.model_validate_json(json.dumps(e["payload"]))
            for e in fresh
            if "operation" in e["payload"] and "requests" not in e["payload"]
        ]

    async def judge(self, number: int) -> None:
        """The goal node's judgment of one change, admitted."""
        judgment = ModelPrLandingGoalJudgedIngress.model_validate(
            {
                "correlation_id": str(uuid4()),
                "repository": REPO,
                "pr_number": number,
                "head_sha": HEAD,
                "verdict": "admitted",
                "observed_at": datetime.now(UTC),
            }
        )
        await self.deliver(
            type(judgment).__name__, judgment.model_dump_json(exclude_unset=True)
        )

    async def ready(self, number: int) -> None:
        """Prompt, reads and goal judgment until the change is ready and quiet.

        Reads run at once; a write the orchestrator asks for is kept for later.
        """
        message = prompt(pr_number=number, ticket_id=TICKET)
        await self.deliver(
            type(message).__name__, message.model_dump_json(exclude_unset=True)
        )
        queue = self._new_commands()
        judged = False
        while queue:
            command = queue.pop(0)
            if not command.operation.value.startswith("read_"):
                self.writes.append(command)
                continue
            if command.operation.value == "read_head_checks" and not judged:
                judged = True
                await self.judge(number)
            await self.run_writer(command)
            queue += self._new_commands()

    async def both_ready_then_write(
        self, order: tuple[int, int] = (FIRST, SECOND)
    ) -> None:
        for number in order:
            await self.ready(number)
        for command in list(self.writes):
            await self.run_writer(command)

    async def recover_stale(self, number: int) -> None:
        """The runtime gives up on the flight, as its recovery sweep writes it."""
        self.sql(
            "UPDATE pr_landing_workflow_state SET in_flight = FALSE, "
            "version = version + 1, payload = payload || %s::jsonb "
            "WHERE landing_key = %s",
            json.dumps(
                {"failure_reason": "stale_in_flight_recovery", "in_flight": False}
            ),
            landing_key(REPO, number),
        )
        await self.judge(number)

    # --- the separate reading part ---

    async def credited(self, reader: Source | None = None) -> list[int]:
        """The changes counted as merged: each only after a separate read agrees.

        The read is a new request to the source host. It takes nothing from the
        writing part but the record to be compared.
        """
        counted = []
        row = self.window_row()
        for number in (FIRST, SECOND):
            stored = self.sql(
                "SELECT 1 FROM pr_landing_workflow_state WHERE landing_key = %s",
                landing_key(REPO, number),
            )
            if not stored or self.outcome(number) != "merged" or row is None:
                continue
            answer = await (reader or self.source).send(
                ModelGithubHttpRequest(
                    method="GET", path=f"/repos/{REPO}/pulls/{number}"
                )
            )
            seen: Any = answer.body
            if (
                seen["number"] == number
                and seen["merged"] is True
                and seen["head"]["sha"] == HEAD
                and seen["merge_commit_sha"] == row.merge_commit_sha
            ):
                counted.append(number)
        return counted


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cluster]:
    with cluster(tmp_path_factory.mktemp("window-pg")) as started:
        yield started


@pytest.fixture
def dsn(server: Cluster, monkeypatch: pytest.MonkeyPatch) -> str:
    created = server.database()
    monkeypatch.setenv("OMNIBASE_INFRA_DB_URL", created)
    return created


def record(world: World) -> tuple[int, int, int]:
    """Squash requests for each change, and every other write."""
    return (
        world.source.squashes(FIRST),
        world.source.squashes(SECOND),
        len(world.source.other_writes),
    )


#: The state the product's own transition gives a row whose merge was answered.
CONFIRMED = window_step(
    EnumPrLandingWindowState.MAY_BE_SENT, EnumPrLandingWindowEvent.ANSWER_MERGED
)


def window(world: World) -> tuple[str, str | None]:
    row = world.window_row()
    assert row is not None
    return row.state.value, row.merge_commit_sha


@pytest.mark.parametrize(
    ("order", "granted"),
    [
        ((FIRST, SECOND), FIRST),
        ((SECOND, FIRST), FIRST),
        ((FIRST, SECOND), SECOND),
        ((SECOND, FIRST), SECOND),
    ],
)
async def test_two_changes_one_head_merges_only_the_granted_one(
    dsn: str, order: tuple[int, int], granted: int
) -> None:
    world = World(dsn, granted)
    other = SECOND if granted == FIRST else FIRST

    await world.both_ready_then_write(order)

    assert [c.pr_number for c in world.writes] == [granted]
    assert record(world) == ((1, 0, 0) if granted == FIRST else (0, 1, 0))
    assert window(world) == (CONFIRMED, COMMIT)
    assert world.outcome(granted) == "merged"
    assert world.stored_row(other).window is None
    assert await world.credited() == [granted]


async def test_two_changes_one_head_lost_answer_is_read_back_not_resent(
    dsn: str,
) -> None:
    world = World(dsn)
    world.source.answer = "lost"

    await world.both_ready_then_write()
    await world.run_writer(world.writes[0])

    assert record(world) == (1, 0, 0)
    assert window(world)[1] == COMMIT
    assert await world.credited() == [FIRST]


async def test_two_changes_one_head_lost_merge_stays_uncertain(dsn: str) -> None:
    world = World(dsn)
    world.source.answer = "lost_open"

    await world.both_ready_then_write()
    await world.run_writer(world.writes[0])

    assert record(world) == (1, 0, 0)
    assert window(world) == ("uncertain", None)
    assert world.outcome(FIRST) != "merged"
    assert await world.credited() == []


async def test_two_changes_one_head_writer_stopped_after_its_mark(dsn: str) -> None:
    world = World(dsn)

    def stop() -> None:
        raise Stopped

    world.after_mark = stop
    await world.ready(FIRST)
    await world.ready(SECOND)
    with pytest.raises(Stopped):
        await world.run_writer(world.writes[0])

    await world.run_writer(world.writes[0])
    assert window(world) == ("may_be_sent", None)
    await world.recover_stale(FIRST)

    assert record(world) == (0, 0, 0)
    assert world.outcome(FIRST) == "uncertain"
    assert await world.credited() == []


async def test_two_changes_one_head_disagreeing_read_gives_no_credit(
    dsn: str,
) -> None:
    world = World(dsn)
    await world.both_ready_then_write()
    reader = Source()
    reader.commits = {FIRST: ANOTHER}

    assert record(world) == (1, 0, 0)
    assert window(world) == (CONFIRMED, COMMIT)
    assert await world.credited(reader) == []


async def test_two_changes_one_head_grant_expires_before_the_send(dsn: str) -> None:
    world = World(dsn)

    def expire() -> None:
        world.ahead = 7200.0

    world.after_claim = expire
    await world.both_ready_then_write()

    assert world.ahead, "the expiry was not reached"
    assert record(world) == (0, 0, 0)
    assert world.answers[-1].detail == "expired_grant"
    assert window(world) == ("unsent", None)
    assert await world.credited() == []


@pytest.mark.parametrize(
    ("pull_base", "reason"),
    [
        # The pull request read still names the old tip.
        (TIP, EnumPrLandingWindowRefusal.MISMATCH_BASE_SHA),
        # The pull request read follows the branch: the command is no longer pending.
        (None, EnumPrLandingWindowRefusal.DISPATCH_NOT_PENDING),
    ],
)
async def test_two_changes_one_head_base_moves_right_before_the_send(
    dsn: str, pull_base: str | None, reason: str
) -> None:
    world = World(dsn)

    def move() -> None:
        world.source.pull_base = pull_base
        world.source.tip = ANOTHER

    world.after_mark = move
    await world.both_ready_then_write()

    assert world.source.tip == ANOTHER, "the move was not reached"
    assert record(world) == (0, 0, 0)
    assert world.answers[-1].detail == reason
    assert window(world) == (EnumPrLandingWindowState.UNSENT, None)
    row = world.window_row()
    assert row is not None
    assert row.reason == reason
    # The workflow row still holds the base commit of the dispatch.
    assert world.stored_row(FIRST).base_sha == TIP
    world.source.tip = TIP
    await world.run_writer(world.writes[0])
    assert record(world) == (0, 0, 0)
    assert await world.credited() == []


async def test_two_changes_one_head_every_message_delivered_twice(dsn: str) -> None:
    world = World(dsn)
    world.times = 2

    await world.both_ready_then_write()

    assert record(world) == (1, 0, 0)
    assert window(world) == (CONFIRMED, COMMIT)
    assert world.outcome(FIRST) == "merged"
    assert await world.credited() == [FIRST]
