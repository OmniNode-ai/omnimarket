# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two changes of one repository under the landing window (OMN-28719).

The real orchestrator takes each message as the runtime does, its command goes
to the real writing part, and only the source host is a stand-in. ``A`` holds
window 1 and its sender dies; ``B`` is granted window 2. A request counts where
it enters the stand-in, never from the writing part's own list.

A read with an ``If-None-Match`` value is answered 304, so a kept ETag shows.
"""

from __future__ import annotations

import asyncio
import json
import re
import threading
from collections.abc import Awaitable, Callable, Coroutine
from datetime import timedelta
from typing import Any
from uuid import uuid4

from omnibase_infra.runtime.state_io.state_store_adapter import (
    CONTEXTVAR_STATE_IO_ROWS,
)
from pydantic import BaseModel

from omnimarket.events.pr_landing.model_pr_landing_observation import landing_key
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingAutobindPrompt,
    ModelPrLandingGoalJudgedIngress,
    ModelPrLandingMergedIngress,
    ModelPrLandingReconcileCommand,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    decode_row,
)
from omnimarket.nodes.node_pr_landing_orchestrator.state_codec import StateIoCodec

from ._builders import answer, check_run, requests_in
from .test_pr_landing_window_dispatch_omn_28609 import (
    COMMIT,
    REPO,
    TICKET,
    TIP,
    Crash,
    WindowStore,
    World,
    document,
    now,
    pr_fact,
)

ROW_KEY = f"landing_window|row|{REPO}"
KEPT_KEY = f"{ROW_KEY}|1"
A, B = 4101, 4202
HEADS = {A: "a" * 40, B: "e" * 40}
NODES = {A: "PR_4101", B: "PR_4202"}
UNSETTLED_STATES = ("consumed", "may_be_sent", "uncertain")


class KeyedStore(WindowStore):
    """The window's rows; the mark is guarded on the row of the named change."""

    def __init__(self, versions: Callable[[str], int]) -> None:
        super().__init__(lambda: 0)
        self.versions = versions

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
        if self.versions(guard_key) != guard_version:
            return False
        return self.compare_and_set(
            key, expected_version, expected_version + 1, payload
        )


class Recorded:
    """Counts the writes of the window row that landed; a case may hook a write."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.writes: list[dict[str, Any]] = []
        self.before_write: Callable[[str, dict[str, Any]], None] | None = None
        self.after_write: Callable[[str, dict[str, Any]], None] | None = None

    def load(self, key: str) -> Any:
        return self.inner.load(key)

    def compare_and_set(self, key: str, expected: int, new: int, payload: str) -> bool:
        document_ = json.loads(payload)
        if self.before_write is not None:
            self.before_write(key, document_)
        landed = self.inner.compare_and_set(key, expected, new, payload)
        if landed:
            self.writes.append({"key": key, **document_})
            if self.after_write is not None:
                self.after_write(key, document_)
        return landed

    def claim_open(self, *args: Any) -> str:
        outcome = self.inner.claim_open(*args)
        if outcome == "won":
            self.writes.append({"key": args[2], **json.loads(args[4])})
        return outcome

    def compare_and_set_guarded(
        self, key: str, expected: int, payload: str, **kwargs: Any
    ) -> bool:
        landed = self.inner.compare_and_set_guarded(key, expected, payload, **kwargs)
        if landed:
            self.writes.append({"key": key, **json.loads(payload)})
        return landed

    def put(self, key: str, payload: str) -> None:
        stored = self.inner.load(key)
        assert self.inner.compare_and_set(
            key, stored.version, stored.version + 1, payload
        )

    def row_writes(self) -> list[dict[str, Any]]:
        return [w for w in self.writes if w["key"] == ROW_KEY]


class Duo(World):
    """Two changes, one window row, one source host."""

    def __init__(self, backend: Any | None = None) -> None:
        super().__init__()
        self.store = Recorded(
            backend
            if backend is not None
            else KeyedStore(lambda key: self.state.get(key, ("", 0))[1])
        )
        # What the source host shows of A on the next unconditional read.
        self.shows: dict[str, Any] = {"merged": True}
        self.pull_reads: list[tuple[int, str | None]] = []
        self.read_fails = False
        # What happens while a request of the sender is under way.
        self.during_merge: Callable[[], Awaitable[None]] | None = None
        self.during_policy_read: dict[int, Callable[[], Awaitable[None]]] = {}
        self.policy_reads = 0
        # The writing part swallows what a request raises; a case reads it here.
        self.hook_errors: list[BaseException] = []

    # --- the runtime ---

    async def deliver(self, message: Any) -> list[BaseModel]:
        key = message.landing_key
        payload, version = self.state.get(key, (None, 0))
        bound = CONTEXTVAR_STATE_IO_ROWS.set({key: (payload, version)})
        try:
            emitted = await self.orchestrator().handle(message)
            written = StateIoCodec().flush(key)
        finally:
            CONTEXTVAR_STATE_IO_ROWS.reset(bound)
        if written is not None:
            self.state[key] = (written, version + 1)
        return emitted

    def row_of(self, pr: int) -> ModelPrLandingWorkflowRow:
        return decode_row(self.state[landing_key(REPO, pr)][0])

    def member_of(self, pr: int) -> Any:
        member = self.row_of(pr).window
        assert member is not None
        return member

    def recover_stale_of(self, pr: int) -> None:
        key = landing_key(REPO, pr)
        payload, version = self.state[key]
        stored = json.loads(payload)
        stored["failure_reason"] = "stale_in_flight_recovery"
        stored["in_flight"] = False
        self.state[key] = (json.dumps(stored), version + 1)

    # --- the window rows ---

    def stored(self, key: str = ROW_KEY) -> dict[str, Any]:
        payload = self.store.load(key).payload
        assert payload is not None, f"no stored row at {key}"
        return json.loads(payload)

    def version(self) -> int:
        return self.store.load(ROW_KEY).version

    def state_word(self) -> str:
        return str(self.stored()["state"])

    def window_row(self) -> ModelPrLandingWindowRow:
        return ModelPrLandingWindowRow.model_validate(self.stored())

    def edit_row(self, **changes: Any) -> None:
        """Change the stored row by hand; ``None`` removes a fact."""
        row = self.stored()
        for name, value in changes.items():
            if value is None:
                row.pop(name, None)
            else:
                row[name] = value
        self.store.put(ROW_KEY, json.dumps(row))

    # --- the source host ---

    def pull_body(self, pr: int) -> dict[str, Any]:
        body: dict[str, Any] = {
            "number": pr,
            "node_id": NODES[pr],
            "state": "open",
            "merged": False,
            "merge_commit_sha": None,
            "head": {"sha": HEADS[pr]},
            "base": {"ref": "dev", "sha": TIP},
        }
        if pr == A:
            if self.shows.get("merged"):
                body.update(state="closed", merged=True, merge_commit_sha=COMMIT)
            body.update(self.shows)
        return body

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        text = json.dumps(request.body)
        body: Any = {}
        status = 200
        pull = re.search(r"/pulls/(\d+)$", request.path)
        if "mergePullRequest(" in text:
            pr = next(n for n, node in NODES.items() if f'"{node}"' in text)
            if self.during_merge is not None:
                meanwhile, self.during_merge = self.during_merge, None
                await self._meanwhile(meanwhile)
            if self.answer == "crash":
                raise Crash
            if self.answer == "lost":
                raise OSError("no answer")
            body = {
                "data": {
                    "mergePullRequest": {
                        "pullRequest": {
                            "number": pr,
                            "merged": True,
                            "mergeCommit": {"oid": COMMIT},
                        }
                    }
                }
            }
        elif "mergeStateStatus" in text:
            pr = B if re.search(rf"\b{B}\b", text) else A
            self.policy_reads += 1
            meanwhile = self.during_policy_read.pop(self.policy_reads, None)
            if meanwhile is not None:
                await self._meanwhile(meanwhile)
            body = {"data": {"repository": self._repository_of(pr)}}
        elif "/branches/" in request.path:
            body = {"commit": {"sha": self.tip}}
        elif pull is not None and request.method == "GET":
            pr = int(pull.group(1))
            self.pull_reads.append((pr, request.if_none_match))
            # Two settlements run side by side interleave here.
            await asyncio.sleep(0)
            if self.read_fails:
                raise OSError("no answer")
            if request.if_none_match is not None:
                status = 304
            else:
                body = self.pull_body(pr)
        return ModelGithubHttpResponse(
            status=status,
            headers={
                "x-ratelimit-limit": "5000",
                "x-ratelimit-remaining": str(self.quota_left),
                "x-ratelimit-used": "1000",
                "x-ratelimit-reset": "4000000000",
                "x-ratelimit-resource": "graphql",
                "etag": 'W/"pull"',
            },
            body=body,
        )

    async def _meanwhile(self, step: Callable[[], Awaitable[None]]) -> None:
        try:
            await step()
        except Exception as error:
            self.hook_errors.append(error)

    def _repository_of(self, pr: int) -> dict[str, Any]:
        repository = self._repository()
        repository["pullRequest"].update(id=NODES[pr], number=pr, headRefOid=HEADS[pr])
        return repository

    # --- the road of one change ---

    def grant(self, pr: int, number: int, **over: Any) -> None:
        """A person's event: the document names this change for this number."""
        fields: dict[str, Any] = {
            "window_number": number,
            "pr_number": pr,
            "pr_node_id": NODES[pr],
            "head_sha": HEADS[pr],
        }
        fields.update(over)
        self.setting = document(number, **fields)

    async def to_the_arm_of(self, pr: int) -> list[BaseModel]:
        """Prompt, read, admit the goal, read the checks: what the arm leg emits."""
        head = HEADS[pr]
        prompt = ModelPrLandingAutobindPrompt.model_validate(
            {
                "block_reason": "receipt_evidence_source_autobind",
                "correlation_id": str(uuid4()),
                "pr_number": pr,
                "repo": REPO,
                "requested_at": now().isoformat(),
                "ticket_id": TICKET,
            }
        )
        (read,) = requests_in(await self.deliver(prompt))
        emitted = await self.deliver(answer(read, pr_state=self.fact(pr)))
        (checks,) = requests_in(emitted)
        await self.deliver(
            ModelPrLandingGoalJudgedIngress.model_validate(
                {
                    "correlation_id": str(uuid4()),
                    "repository": REPO,
                    "pr_number": pr,
                    "head_sha": head,
                    "verdict": "admitted",
                    "observed_at": now(),
                }
            )
        )
        return await self.deliver(
            answer(checks, check_runs=(check_run("CI", 1, 1, head=head),))
        )

    def fact(self, pr: int) -> Any:
        return pr_fact(pr_number=pr, head_sha=HEADS[pr], pr_node_id=NODES[pr])

    async def reconcile_pass(
        self, pr: int, minutes: int = 10
    ) -> tuple[list[BaseModel], list[ModelPrLandingGithubRequest]]:
        """ONLY a reconcile command of this change, its reads answered."""
        later = ModelPrLandingReconcileCommand.model_validate(
            {
                "repository": REPO,
                "pr_number": pr,
                "requested_at": now() + timedelta(minutes=minutes),
                "tick_id": f"tick-{minutes}",
            }
        )
        emitted = await self.deliver(later)
        reads: list[ModelPrLandingGithubRequest] = []
        queue = [
            r for r in requests_in(emitted) if r.operation.value.startswith("read_")
        ]
        while queue:
            request = queue.pop(0)
            reads.append(request)
            if request.etag is not None:
                reply = answer(request, not_modified=True)
            elif request.operation.value == "read_pr_state":
                reply = answer(request, pr_state=self.fact(pr))
            else:
                reply = answer(
                    request, check_runs=(check_run("CI", 1, 1, head=HEADS[pr]),)
                )
            more = await self.deliver(reply)
            emitted += more
            queue += [
                r for r in requests_in(more) if r.operation.value.startswith("read_")
            ]
        return emitted, reads

    async def command_of(self, pr: int, number: int) -> ModelPrLandingGithubRequest:
        self.grant(pr, number)
        emitted = await self.to_the_arm_of(pr)
        commands = merges_in(emitted)
        assert len(commands) == 1, f"no window command for {pr}: {reasons_of(emitted)}"
        return commands[0]

    async def merged_observed(self, pr: int) -> None:
        await self.deliver(
            ModelPrLandingMergedIngress.model_validate(
                {
                    "event_id": f"merged-{pr}",
                    "repo": REPO,
                    "branch": "dev",
                    "pr_number": pr,
                    "ticket": TICKET,
                    "merged_at": now().isoformat(),
                }
            )
        )

    # --- A's sender dies ---

    async def die(self, point: str) -> None:
        """A's command runs and its sender dies at ``point``; no leg of A follows.

        ``consumed``: after the claim, before the mark. ``may_be_sent``: at the
        send. ``answered``: after the answer, before the ending write.
        ``uncertain``: the answer is lost and the change still reads open.
        """
        command = await self.command_of(A, 1)
        if point == "uncertain":
            self.answer = "lost"
            self.shows = {"merged": False}
            await self.effect().handle(command)
        elif point == "consumed":
            self.on_facts, self.on_facts_at = _die, self.facts_reads + 1
            await _expect_death(self.effect().handle(command))
        elif point == "may_be_sent":
            self.answer = "crash"
            await _expect_death(self.effect().handle(command))
        else:
            assert point == "answered", point
            self.store.before_write = _die_at_the_ending
            await _expect_death(self.effect().handle(command))
            self.store.before_write = None
        self.answer = "merged"
        self.shows = {"merged": True}
        self.pull_reads.clear()

    # --- B's grant ---

    async def grant_b(self) -> list[BaseModel]:
        self.grant(B, 2)
        return await self.to_the_arm_of(B)

    async def run_settles(self, emitted: list[BaseModel]) -> list[Any]:
        """The settle requests among what was emitted, run by the writing part."""
        answers = []
        for request in settles_in(emitted):
            result = await self.effect().handle(request)
            if result is not None:
                answers.append(result)
        return answers


def run_now(running: Coroutine[Any, Any, Any]) -> None:
    """Run one coroutine to its end from inside a synchronous store hook."""
    failed: list[BaseException] = []

    def work() -> None:
        try:
            asyncio.run(running)
        except BaseException as error:  # the caller's thread must see it
            failed.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    if failed:
        raise failed[0]


def settle_command(world: Duo, **over: Any) -> ModelPrLandingGithubRequest:
    """The settle request for the row as it is now, as the workflow sends it."""
    fields: dict[str, Any] = {
        "correlation_id": str(uuid4()),
        "operation": "settle_window",
        "mode": "enforce",
        "repository": REPO,
        "pr_number": B,
        "head_sha": HEADS[B],
        "window_number": 1,
        "window_row_version": world.version(),
    }
    fields.update(over)
    return ModelPrLandingGithubRequest.model_validate(fields)


def _die() -> None:
    raise Crash


def _die_at_the_ending(key: str, payload: dict[str, Any]) -> None:
    if key == ROW_KEY and payload.get("state") in ("reconciled", "uncertain"):
        raise Crash


async def _expect_death(running: Any) -> None:
    try:
        await running
    except Crash:
        return
    raise AssertionError("the sender was to die and returned")


def settles_in(emitted: list[BaseModel]) -> list[ModelPrLandingGithubRequest]:
    return [r for r in requests_in(emitted) if r.operation.value == "settle_window"]


def the_settle(emitted: list[BaseModel]) -> ModelPrLandingGithubRequest:
    found = settles_in(emitted)
    assert len(found) == 1, f"one settle request was to be sent, {len(found)} were"
    return found[0]


def merges_in(emitted: list[BaseModel]) -> list[ModelPrLandingGithubRequest]:
    return [r for r in requests_in(emitted) if r.operation.value == "arm_auto_merge"]


def reasons_of(emitted: list[BaseModel]) -> list[str]:
    return [reason for e in emitted if (reason := getattr(e, "withheld_reason", None))]
