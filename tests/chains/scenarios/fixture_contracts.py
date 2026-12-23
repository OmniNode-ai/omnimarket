# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fixture nodes for the runner's routing, fan-out and nested-field tests (OMN-28227).

The contracts are built from the typed core models; the handlers answer the way an
effect, a reducer or an orchestrator node does.
"""

from __future__ import annotations

from pathlib import Path
from uuid import UUID, uuid4

import yaml
from omnibase_core.enums.enum_chain_scenario_break import EnumChainScenarioBreak
from omnibase_core.enums.enum_chain_scenario_kind import EnumChainScenarioKind
from omnibase_core.enums.enum_chain_scenario_oracle_basis import (
    EnumChainScenarioOracleBasis,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_case import (
    ModelChainScenarioCase,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_expected_event import (
    ModelChainScenarioExpectedEvent,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_input import (
    ModelChainScenarioInput,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_oracle import (
    ModelChainScenarioOracle,
)
from omnibase_core.models.contracts.subcontracts.model_chain_scenario_subcontract import (
    ModelChainScenarioSubcontract,
)
from pydantic import BaseModel, ConfigDict, JsonValue

from omnimarket.handlers.chain_scenarios.assertions import assert_scenario
from omnimarket.handlers.chain_scenarios.errors import (
    ChainScenarioAssertionError,
    EnumChainAssertionCode,
)
from omnimarket.handlers.chain_scenarios.model_chain_scenario_overlay import (
    load_overlay,
)
from omnimarket.handlers.chain_scenarios.runner import ChainScenarioNode

_DECLARED = yaml.safe_load(
    (Path(__file__).parent / "fixtures" / "fanout" / "declaration.yaml").read_text(
        encoding="utf-8"
    )
)
IN, OTHER_IN, UNCLAIMED_IN = _DECLARED["event_bus"]["subscribe_topics"]
OPENED, READ, CLOSED, STAMPED = _DECLARED["event_bus"]["publish_topics"]
MODULE = "tests.chains.scenarios.fixture_contracts"


class ModelFixtureOpen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int = 1
    correlation_id: str = ""


class ModelFixtureState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: str
    number: int


class ModelFixtureStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str


class ModelFixtureOpened(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    state: ModelFixtureState
    steps: tuple[ModelFixtureStep, ...]
    skipped: tuple[ModelFixtureStep, ...] = ()


class ModelFixtureRead(BaseModel):
    """A command the node issues; it carries an id of its own."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID
    number: int


class ModelFixtureStamped(BaseModel):
    """An event (not a command) whose payload states the correlation id of the run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: str
    number: int


class ModelFixtureClosed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    number: int


def opened(number: int) -> ModelFixtureOpened:
    return ModelFixtureOpened(
        state=ModelFixtureState(state="READY", number=number),
        steps=(ModelFixtureStep(kind="arm"), ModelFixtureStep(kind="read")),
    )


class HandlerFanout:
    """Answers one input with a command of its own, then a state event."""

    async def handle(self, request: ModelFixtureOpen) -> list[BaseModel]:
        return [
            ModelFixtureRead(correlation_id=uuid4(), number=request.number),
            opened(request.number),
        ]


class HandlerCommandOnly:
    async def handle(self, request: ModelFixtureOpen) -> list[BaseModel]:
        return [ModelFixtureRead(correlation_id=uuid4(), number=request.number)]


class HandlerWrongStamp:
    """Answers with an event that carries an id that is not the run's."""

    async def handle(self, request: ModelFixtureOpen) -> list[BaseModel]:
        return [ModelFixtureStamped(correlation_id=str(uuid4()), number=request.number)]


class HandlerOpened:
    def handle(self, request: ModelFixtureOpen) -> ModelFixtureOpened:
        return opened(request.number)


class HandlerClosed:
    def handle(self, request: ModelFixtureOpen) -> ModelFixtureClosed:
        return ModelFixtureClosed(number=request.number)


def route(handler: str, topic: str | None) -> dict[str, object]:
    entry: dict[str, object] = {"handler": {"module": MODULE, "name": handler}}
    if topic is not None:
        entry["topic"] = topic
    return entry


def event(topic: str, **fields: JsonValue) -> ModelChainScenarioExpectedEvent:
    return ModelChainScenarioExpectedEvent(topic=topic, fields=fields)


def case(
    *expected: ModelChainScenarioExpectedEvent,
    topic: str = IN,
    name: str = "golden",
    correlation_field: str | None = "correlation_id",
    payload: dict[str, JsonValue] | None = None,
) -> ModelChainScenarioCase:
    return ModelChainScenarioCase(
        case_name=name,
        kind=EnumChainScenarioKind.GOLDEN,
        input=ModelChainScenarioInput(
            topic=topic,
            payload={"number": 7} if payload is None else payload,
            correlation_field=correlation_field,
        ),
        expected_events=expected,
        oracle=ModelChainScenarioOracle(
            basis=EnumChainScenarioOracleBasis.STATED_BY_PERSON,
            statement="stated for the fixture",
        ),
        breaks=(
            EnumChainScenarioBreak.DROP_TERMINAL_PUBLISH,
            EnumChainScenarioBreak.WRONG_CORRELATION_ID,
        ),
    )


def node(
    tmp_path: Path,
    routes: list[dict[str, object]],
    cases: tuple[ModelChainScenarioCase, ...],
    *,
    success_topic: str = OPENED,
) -> ChainScenarioNode:
    scenario = ModelChainScenarioSubcontract(
        schema_version=1, success_topic=success_topic, cases=cases
    )
    document = {
        **_DECLARED,
        "handler_routing": {"handlers": routes},
        "chain_scenarios": scenario.model_dump(mode="json"),
    }
    path = tmp_path / "contract.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return ChainScenarioNode(path, load_overlay())


async def verdict(
    subject: ChainScenarioNode,
    injected_break: EnumChainScenarioBreak | None = None,
    name: str = "golden",
) -> EnumChainAssertionCode | None:
    """The assertion code the named case fails with, or ``None`` when it holds."""
    chosen = next(c for c in subject.scenario.cases if c.case_name == name)
    run = await subject.run(chosen, injected_break)
    try:
        assert_scenario(run, chosen, subject.scenario)
    except ChainScenarioAssertionError as exc:
        return exc.code
    return None
