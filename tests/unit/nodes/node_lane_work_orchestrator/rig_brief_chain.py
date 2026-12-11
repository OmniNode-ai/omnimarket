# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An in-memory bus wired from the nodes' contracts alone: the start step's brief hops (OMN-26823).

Each node subscribes to the topics its contract's ``event_bus.subscribe_topics`` lists and publishes only
to the topics its ``publish_topics`` list, so a hop a contract does not declare delivers nothing and the
chain stalls. The orchestrator folds through its own handler classes; the brief node and the brief writer
run their real handlers.
"""

from __future__ import annotations

import importlib
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel

from omnimarket.nodes.node_lane_work_orchestrator.event_topics import (
    ROLE_INGRESS,
    ROLE_WORKER_START,
    topic_for,
)
from omnimarket.nodes.node_lane_work_orchestrator.handlers.handler_lane_work_intake import (
    HandlerLaneWorkIntake,
)
from omnimarket.nodes.node_lane_work_orchestrator.models.model_lane_work_fold_result import (
    ModelLaneWorkFoldResult,
)
from omnimarket.nodes.node_lane_work_orchestrator.models.model_lane_work_ingress import (
    ModelLaneWorkIngress,
)
from omnimarket.nodes.node_lane_work_orchestrator.orchestration.lane_work_orchestrator import (
    LaneWorkOrchestrator,
)

NODES = Path(__file__).resolve().parents[4] / "src" / "omnimarket" / "nodes"
ORCHESTRATOR = "node_lane_work_orchestrator"
BRIEF_NODE = "node_lane_work_worker_brief_compute"
WRITE_NODE = "node_lane_work_worker_brief_write_effect"
CHAIN_NODES = (ORCHESTRATOR, BRIEF_NODE, WRITE_NODE)
Payload = dict[str, Any]


@dataclass(frozen=True)
class Delivery:
    """One publish: who sent it, where, what, and what the probe read at that moment."""

    source: str
    topic: str
    payload: Payload
    probe: object


@dataclass
class ContractBus:
    """Routes each publish to the handlers whose contract subscribes to its topic."""

    orchestrator: LaneWorkOrchestrator
    contracts_root: Path = NODES
    probe: Callable[[], object] = lambda: None
    published: list[Delivery] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._queue: deque[Delivery] = deque()
        self._routes: dict[str, list[Callable[[Payload], None]]] = defaultdict(list)
        self._publishes: dict[str, set[str]] = {}
        for node in CHAIN_NODES:
            contract = self._contract(node)
            bus = contract.get("event_bus", {})
            self._publishes[node] = set(bus.get("publish_topics", []))
            if node == ORCHESTRATOR:
                self._wire_orchestrator(contract, set(bus.get("subscribe_topics", [])))
            else:
                self._wire_command_node(node, contract)

    def _contract(self, node: str) -> dict[str, Any]:
        text = (self.contracts_root / node / "contract.yaml").read_text()
        return dict(yaml.safe_load(text))

    @staticmethod
    def _model(module: str, name: str) -> type[BaseModel]:
        found = getattr(importlib.import_module(module), name)
        assert issubclass(found, BaseModel)
        return found

    def _wire_orchestrator(
        self, contract: dict[str, Any], subscribed: set[str]
    ) -> None:
        intake = HandlerLaneWorkIntake(self.orchestrator)
        for entry in contract["handler_routing"]["handlers"]:
            topic = entry["topic"]
            handler = entry["handler"]["name"]
            if topic not in subscribed or handler not in (
                "HandlerLaneWorkFold",
                "HandlerLaneWorkIntake",
            ):
                continue
            model = self._model(
                entry["event_model"]["module"], entry["event_model"]["name"]
            )
            self._routes[topic].append(
                lambda payload, model=model, handler=handler: self._orchestrate(
                    handler, intake, model.model_validate(payload)
                )
            )

    def _orchestrate(
        self, handler: str, intake: HandlerLaneWorkIntake, message: BaseModel
    ) -> None:
        if handler == "HandlerLaneWorkFold":
            assert isinstance(message, ModelLaneWorkIngress)
            self.emit(self.orchestrator.handle(message))
            return
        for ingress in intake.handle(message):
            self.publish(
                ORCHESTRATOR,
                topic_for(ROLE_INGRESS),
                ingress.model_dump(mode="json"),
            )

    def _wire_command_node(self, node: str, contract: dict[str, Any]) -> None:
        handler_cls = getattr(
            importlib.import_module(contract["handler"]["module"]),
            contract["handler"]["class"],
        )
        in_model = self._model(
            contract["input_model"]["module"], contract["input_model"]["name"]
        )
        handler = handler_cls()
        for topic in contract["event_bus"]["subscribe_topics"]:
            self._routes[topic].append(
                lambda payload, node=node, handler=handler, in_model=in_model, contract=contract: (
                    self.publish(
                        node,
                        contract["terminal_event"],
                        handler.handle(in_model.model_validate(payload)).model_dump(
                            mode="json"
                        ),
                    )
                )
            )

    def emit(self, result: ModelLaneWorkFoldResult) -> None:
        """Publish what a fold published, each on its role's topic."""
        for output in result.published:
            self.publish(ORCHESTRATOR, topic_for(output.role), output.payload)

    def publish(self, source: str, topic: str, payload: Payload) -> None:
        declared = self._publishes.get(source)
        if declared is not None:
            assert topic in declared, (
                f"{source} publishes {topic}, which its contract does not declare"
            )
        delivery = Delivery(source, topic, payload, self.probe())
        self.published.append(delivery)
        self._queue.append(delivery)

    def run(self) -> None:
        """Deliver every queued publish to its subscribers, until the queue is empty."""
        while self._queue:
            delivery = self._queue.popleft()
            for route in self._routes.get(delivery.topic, []):
                route(delivery.payload)

    def on(self, topic: str) -> list[Delivery]:
        return [d for d in self.published if d.topic == topic]

    def launch_units(self) -> list[Delivery]:
        return self.on(topic_for(ROLE_WORKER_START))


def copy_contracts(
    target: Path, edit: Callable[[str, dict[str, Any]], None] | None = None
) -> Path:
    """The chain's contracts copied under ``target``, each passed through ``edit(node, contract)``."""
    for node in CHAIN_NODES:
        contract = dict(yaml.safe_load((NODES / node / "contract.yaml").read_text()))
        if edit is not None:
            edit(node, contract)
        (target / node).mkdir(parents=True, exist_ok=True)
        (target / node / "contract.yaml").write_text(yaml.safe_dump(contract))
    return target
