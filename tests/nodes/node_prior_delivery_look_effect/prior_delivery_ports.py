# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""In-memory ports for the checks of the prior-delivery look (OMN-28678). The queue offers no way to write."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from omnimarket.enums.enum_prior_delivery_look import EnumPriorDeliveryContractState
from omnimarket.models.model_prior_delivery_look import (
    ModelPriorDeliveryBase,
    ModelPriorDeliveryCompletedKey,
    ModelPriorDeliveryContract,
    ModelPriorDeliveryPlace,
    ModelPriorDeliveryQuote,
)
from omnimarket.models.model_prior_delivery_look_step import (
    ModelPriorDeliveryLine,
    ModelPriorDeliveryLookRequest,
    ModelPriorDeliveryLookResult,
    ModelPriorDeliveryPass,
    ModelPriorDeliveryRecord,
)
from omnimarket.nodes.node_prior_delivery_comparison_compute import (
    HandlerPriorDeliveryComparison,
)
from omnimarket.nodes.node_prior_delivery_finding_compute import (
    HandlerPriorDeliveryFindingCompute,
)
from omnimarket.nodes.node_prior_delivery_look_effect import HandlerPriorDeliveryLook
from omnimarket.nodes.node_prior_delivery_next_line_compute import (
    HandlerPriorDeliveryNextLineCompute,
)
from omnimarket.protocols.protocol_prior_delivery_look import PriorDeliveryPortError
from tests.nodes.node_prior_delivery_finding_compute.prior_delivery_fixtures import (
    COMMIT,
    contract,
    line,
)

BASE = ModelPriorDeliveryBase(repository="omnimarket", base="dev")


class Killed(BaseException):
    """The process dies inside a line."""


class Clock:
    def __init__(self) -> None:
        self.at = datetime(2026, 12, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at

    def spend(self, seconds: float) -> None:
        self.at += timedelta(seconds=seconds)


def waiting(
    line_id: str, position: int, ticket: str = "OMN-7", **more: Any
) -> ModelPriorDeliveryLine:
    values: dict[str, Any] = {
        "line_id": line_id,
        "position": position,
        "text_digest": f"text-{line_id}",
        "ticket": ticket,
        "code": True,
        "bases": (BASE,),
        "proves": ("AC1",),
        "appends": (),
        "quotes": (ModelPriorDeliveryQuote(label="AC1", statement=line()),),
        "read_at": "2026-12-01T00:00:00Z",
        "quoted_digest": f"quoted-{line_id}",
    }
    return ModelPriorDeliveryLine(**(values | more))


class Queue:
    def __init__(self, clock: Clock, *lines: ModelPriorDeliveryLine) -> None:
        self.clock, self.lines = clock, list(lines)
        self.calls: list[tuple[str, float]] = []
        self.fail: tuple[str, str] | None = None

    def waiting_code_lines(
        self, observed_at: datetime, seconds_left: float
    ) -> tuple[ModelPriorDeliveryLine, ...]:
        self.calls.append(("waiting_code_lines", seconds_left))
        if self.fail:
            raise PriorDeliveryPortError(*self.fail)
        return tuple(self.lines)


class Contracts:
    """``cost`` seconds per ticket read; ``broken`` tickets fail; ``kill`` tickets end the process."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.commit: str | None = COMMIT
        self.cost: dict[str, float] = {}
        self.broken: set[str] = set()
        self.kill: set[str] = set()
        self.reads: list[tuple[str, str]] = []
        self.pins: list[ModelPriorDeliveryBase] = []
        self.commits: dict[ModelPriorDeliveryBase, str | None] = {}

    def pin(self, base: ModelPriorDeliveryBase, seconds_left: float) -> str | None:
        self.pins.append(base)
        return self.commits.get(base, self.commit)

    def read(
        self,
        ticket: str,
        commit: str,
        base: ModelPriorDeliveryBase,
        seconds_left: float,
    ) -> ModelPriorDeliveryContract:
        self.reads.append((ticket, commit))
        self.clock.spend(self.cost.get(ticket, 1.0))
        if ticket in self.kill:
            raise Killed
        path = f"contracts/{ticket}.yaml"
        if ticket in self.broken:
            return ModelPriorDeliveryContract(
                state=EnumPriorDeliveryContractState.FAILED,
                path=path,
                commit=commit,
                sha256=None,
                text=None,
                unavailable="time",
            )
        text = contract(ticket=ticket)
        return ModelPriorDeliveryContract(
            state=EnumPriorDeliveryContractState.TEXT,
            path=path,
            commit=commit,
            sha256=hashlib.sha256(text.encode()).hexdigest(),
            text=text,
            unavailable=None,
        )


class Store:
    def __init__(self) -> None:
        self.records: list[ModelPriorDeliveryRecord] = []
        self.passes: list[ModelPriorDeliveryPass] = []
        self.stored_place: ModelPriorDeliveryPlace | None = None
        self.events: list[str] = []
        self.refuse: set[str] = set()

    def completed_keys(self) -> tuple[ModelPriorDeliveryCompletedKey, ...]:
        return tuple(
            ModelPriorDeliveryCompletedKey(
                line_id=r.line_id,
                text_digest=r.text_digest,
                commit_key=r.commit_key or "",
            )
            for r in self.records
            if r.completed
        )

    def place(self) -> ModelPriorDeliveryPlace | None:
        return self.stored_place

    def set_place(self, place: ModelPriorDeliveryPlace) -> None:
        self.events.append(f"place:{place.line_id}")
        if "set_place" in self.refuse:
            raise PriorDeliveryPortError("set_place", "refused")
        self.stored_place = place

    def put(self, record: ModelPriorDeliveryRecord) -> bool:
        self.events.append(f"put:{record.line_id}")
        if record.line_id in self.refuse:
            raise PriorDeliveryPortError("put", "refused")
        if record.completed and any(
            (r.line_id, r.text_digest, r.commit_key)
            == (record.line_id, record.text_digest, record.commit_key)
            for r in self.records
            if r.completed
        ):
            return False
        self.records.append(record)
        return True

    def put_pass(self, record: ModelPriorDeliveryPass) -> None:
        self.passes.append(record)


class Settings:
    def __init__(self, bound: int | None) -> None:
        self.bound = bound

    def time_bound_seconds(self) -> int | None:
        return self.bound


class World:
    """The step with its ports; ``run`` is one pass through the public entry."""

    def __init__(self, *lines: ModelPriorDeliveryLine, bound: int | None = 100) -> None:
        self.clock = Clock()
        self.queue = Queue(self.clock, *lines)
        self.contracts = Contracts(self.clock)
        self.store = Store()
        self.settings = Settings(bound)
        self.asked: list[str] = []

    def get_service(self, key: type) -> Any:
        self.asked.append(key.__name__)
        return {
            "ProtocolPriorDeliverySettings": self.settings,
            "ProtocolClock": self.clock,
            "ProtocolPriorDeliveryStore": self.store,
            "ProtocolPriorDeliveryQueue": self.queue,
            "ProtocolPriorDeliveryContracts": self.contracts,
            "ProtocolPriorDeliveryNextLine": HandlerPriorDeliveryNextLineCompute(),
            "ProtocolPriorDeliveryComparison": HandlerPriorDeliveryComparison(),
            "ProtocolPriorDeliveryFinding": HandlerPriorDeliveryFindingCompute(),
        }[key.__name__]

    def run(self) -> ModelPriorDeliveryLookResult:
        handler = HandlerPriorDeliveryLook(self)
        return handler.handle(ModelPriorDeliveryLookRequest(correlation_id="check"))

    def looked(self) -> list[str]:
        return [r.line_id for r in self.store.records]


def three(**bound: Any) -> World:
    return World(
        waiting("a", 0, "OMN-1"),
        waiting("b", 1, "OMN-2"),
        waiting("c", 2, "OMN-3"),
        **bound,
    )
