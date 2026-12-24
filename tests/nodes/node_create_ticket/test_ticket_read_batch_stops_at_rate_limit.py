# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read_batch stops calling Linear at the first rate-limit answer (OMN-27938).

Built from the recorded 2026-12-24T06:16:19Z batch: 161 tickets, 161 posts, 159 of them
answered 429. The real omnibase_infra Linear adapter runs over a fake HTTP transport, so
each post counted here is one the node really sent.
"""

from __future__ import annotations

import asyncio
import email.message
import json
import urllib.error
from pathlib import Path
from typing import cast

import httpx
import pytest
import yaml
from omnibase_infra.adapters.project_tracker.linear_graphql_project_tracker_adapter import (
    AdapterLinearGraphQLProjectTracker,
)

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelTicketBatchEntry,
)
from omnimarket.nodes.node_create_ticket import HandlerCreateTicket
from omnimarket.nodes.node_create_ticket.handlers.handler_create_ticket import (
    LinearTicketClientProtocol,
)

pytestmark = pytest.mark.unit

RECORDED_TICKETS = 161
RECORDED_429 = 159
ANSWERED = RECORDED_TICKETS - RECORDED_429
_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_create_ticket/contract.yaml"
)


class _Linear:
    """Linear behind the real adapter: answers ``answered`` posts, then 429 to every post."""

    def __init__(self, answered: int) -> None:
        self.answered = answered
        self.posts = 0
        self.first_429_answered = False
        self.posts_after_first_429 = 0
        self.in_flight = 0
        self.most_in_flight = 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.posts += 1
        number = self.posts
        if self.first_429_answered:
            self.posts_after_first_429 += 1
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        await asyncio.sleep(0.001)
        self.in_flight -= 1
        if number > self.answered:
            self.first_429_answered = True
            return httpx.Response(429, json={})
        ticket_id = json.loads(request.content)["variables"]["id"]
        issue = {
            "id": ticket_id,
            "identifier": ticket_id,
            "title": "t",
            "state": {"name": "Backlog"},
        }
        return httpx.Response(200, json={"data": {"issue": issue}})


class _Chain:
    """The chain reader: counts its calls and answers, or raises urllib's 429."""

    def __init__(self, *, rate_limited: bool) -> None:
        self.rate_limited = rate_limited
        self.calls = 0

    def read_chain(self, ticket_id: str) -> tuple[str, str, str]:
        self.calls += 1
        if self.rate_limited:
            raise urllib.error.HTTPError(
                "https://linear.invalid",
                429,
                "Too Many Requests",
                email.message.Message(),
                None,
            )
        return ("", "", "")


class _Store:
    def __init__(self, document: dict[str, object]) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        if overlay_id != "node_create_ticket":
            return None
        return {"document": self.document, "revision": 1}


def _ids(count: int) -> list[str]:
    return [f"OMN-{28000 + n}" for n in range(count)]


def _read_batch(
    linear: _Linear, count: int, chain: _Chain | None = None
) -> list[ModelTicketBatchEntry]:
    tracker = AdapterLinearGraphQLProjectTracker(
        api_key="unit-test-key",
        client=httpx.AsyncClient(transport=httpx.MockTransport(linear)),
    )
    handler = HandlerCreateTicket(
        linear_client=cast("LinearTicketClientProtocol | None", chain), tracker=tracker
    )
    request = ModelCreateTicketRequest.model_validate(
        {"operation": "read_batch", "ticket_ids": _ids(count)}
    )
    return handler.handle(request).batch


def _contract_bound() -> int:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return int(contract["read_batch"]["max_concurrent_reads"])


def test_recorded_batch_stops_posting_at_the_first_rate_limit_answer() -> None:
    linear = _Linear(ANSWERED)
    batch = _read_batch(linear, RECORDED_TICKETS)
    assert linear.posts < RECORDED_TICKETS
    assert linear.posts_after_first_429 == 0
    assert linear.posts <= ANSWERED + _contract_bound()
    assert [e.ticket_id for e in batch] == _ids(RECORDED_TICKETS)
    assert sum(e.read for e in batch) == ANSWERED
    assert {e.unread_reason for e in batch if not e.read} == {"rate_limited"}


def test_a_rate_limited_chain_read_stops_the_batch() -> None:
    linear = _Linear(RECORDED_TICKETS)
    chain = _Chain(rate_limited=True)
    batch = _read_batch(linear, RECORDED_TICKETS, chain=chain)
    bound = _contract_bound()
    assert linear.posts <= bound
    assert chain.calls <= bound
    read = [e for e in batch if e.read]
    assert {e.chain_unread_reason for e in read} == {"rate_limited"}
    assert not any(e.chain_read for e in read)
    assert {e.unread_reason for e in batch if not e.read} == {"rate_limited"}
    assert len(batch) == RECORDED_TICKETS


def test_the_settings_store_bounds_how_many_reads_run_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _Store({"read_batch_max_concurrent_reads": 3})
    monkeypatch.setattr(
        customer_path_settings, "declared_store_from_inputs", lambda *_: store
    )
    linear = _Linear(RECORDED_TICKETS)
    chain = _Chain(rate_limited=False)
    batch = _read_batch(linear, 20, chain=chain)
    assert all(e.read for e in batch)
    assert linear.most_in_flight == 3


def test_the_contract_bounds_reads_when_the_store_holds_no_record() -> None:
    linear = _Linear(RECORDED_TICKETS)
    batch = _read_batch(linear, RECORDED_TICKETS, chain=_Chain(rate_limited=False))
    assert all(e.read for e in batch)
    assert linear.most_in_flight == _contract_bound()


def test_an_error_that_is_no_rate_limit_does_not_stop_the_batch() -> None:
    class _OneBroken(_Linear):
        async def __call__(self, request: httpx.Request) -> httpx.Response:
            if json.loads(request.content)["variables"]["id"] == "OMN-28001":
                self.posts += 1
                return httpx.Response(400, json={})
            return await super().__call__(request)

    linear = _OneBroken(RECORDED_TICKETS)
    batch = _read_batch(linear, 40, chain=_Chain(rate_limited=False))
    assert linear.posts == 40
    assert [e.ticket_id for e in batch if not e.read] == ["OMN-28001"]
    assert batch[1].unread_reason == "InfraConnectionError"
