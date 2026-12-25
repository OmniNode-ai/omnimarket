# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runner runs the handler entry that claims the input topic, as the runtime does."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from omnibase_infra.runtime.auto_wiring.discovery import _parse_contract
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    _topics_for_handler_entry,
)

from omnimarket.handlers.chain_scenarios import runner
from omnimarket.handlers.chain_scenarios.errors import ChainScenarioRouteError
from omnimarket.handlers.chain_scenarios.model_chain_scenario_overlay import (
    load_overlay,
)
from tests.chains.scenarios.fixture_contracts import (
    IN,
    MODULE,
    OPENED,
    READ,
    STAMPED,
    case,
    event,
    node,
    route,
    verdict,
)

pytestmark = pytest.mark.unit

_NODES = Path(__file__).resolve().parents[3] / "src" / "omnimarket" / "nodes"


def _elsewhere(handler: str, topic: str = STAMPED) -> dict[str, object]:
    return {**route(handler), "topic": topic}


def _untopiced(handler: str) -> dict[str, object]:
    return {"handler": {"module": MODULE, "name": handler}}


def _opened_case(
    tmp_path: Path, routes: list[dict[str, object]]
) -> runner.ChainScenarioNode:
    return node(tmp_path, routes, (case(event(OPENED, **{"state.number": 7})),))


async def test_the_second_entry_runs_when_it_claims_the_topic(tmp_path: Path) -> None:
    subject = _opened_case(
        tmp_path, [_elsewhere("HandlerFanout"), route("HandlerOpened")]
    )
    assert await verdict(subject) is None


async def test_the_third_of_three_entries_runs(tmp_path: Path) -> None:
    subject = _opened_case(
        tmp_path,
        [
            _elsewhere("HandlerFanout"),
            _elsewhere("HandlerWrongStamp", READ),
            route("HandlerOpened"),
        ],
    )
    assert await verdict(subject) is None


async def test_the_chosen_entrys_event_model_is_applied_not_the_first_entrys(
    tmp_path: Path,
) -> None:
    first = {
        **_elsewhere("HandlerFanout"),
        "event_model": {"module": MODULE, "name": "ModelFixtureState"},
    }
    chosen = {
        **route("HandlerOpened"),
        "event_model": {"module": MODULE, "name": "ModelFixtureOpen"},
    }
    assert await verdict(_opened_case(tmp_path, [first, chosen])) is None


@pytest.mark.parametrize(
    ("routes", "problem", "named"),
    [
        (
            [_elsewhere("HandlerOpened"), _elsewhere("HandlerFanout", READ)],
            "no handler entry claims",
            ("HandlerOpened", "HandlerFanout"),
        ),
        (
            [_untopiced("HandlerOpened"), _untopiced("HandlerFanout")],
            "2 handler entries claim",
            ("HandlerOpened", "HandlerFanout"),
        ),
    ],
    ids=["none", "two"],
)
async def test_an_unclaimed_or_twice_claimed_topic_is_refused_unbuilt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    routes: list[dict[str, object]],
    problem: str,
    named: tuple[str, ...],
) -> None:
    subject = _opened_case(tmp_path, routes)
    monkeypatch.setattr(
        subject, "_build_handler", lambda *_: pytest.fail("a handler was built")
    )
    with pytest.raises(ChainScenarioRouteError) as refusal:
        await verdict(subject)
    for part in (problem, IN, *named):
        assert part in str(refusal.value)


async def test_a_single_top_level_handler_is_run(tmp_path: Path) -> None:
    built = _opened_case(tmp_path, [route("HandlerFanout")])
    document = yaml.safe_load(built.contract_path.read_text(encoding="utf-8"))
    del document["handler_routing"]
    document["handler"] = {"module": MODULE, "class": "HandlerOpened"}
    built.contract_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    assert (
        await verdict(runner.ChainScenarioNode(built.contract_path, load_overlay()))
        is None
    )


def _runtime_claimants(contract_path: Path, topic: str) -> list[tuple[str, str]]:
    contract = _parse_contract(
        contract_path=contract_path,
        entry_point_name=contract_path.parent.name,
        package_name="local",
        package_version="0.0.0",
    )
    assert contract.handler_routing is not None
    return [
        (entry.handler.name, str(entry.operation))
        for entry in contract.handler_routing.handlers
        if topic in _topics_for_handler_entry(contract, entry)
    ]


def _assert_same_choice(contract_path: Path, topic: str) -> None:
    expected = _runtime_claimants(contract_path, topic)
    if len(expected) != 1:
        with pytest.raises(ChainScenarioRouteError):
            runner.claiming_entry(contract_path, topic)
        return
    chosen = runner.claiming_entry(contract_path, topic)
    assert [(chosen.handler.name, str(chosen.operation))] == expected


def _real_contracts() -> list[tuple[str, str]]:
    """Every (node, topic) a scenario states, plus two real multi-handler nodes."""
    pairs: list[tuple[str, str]] = []
    for path in sorted(_NODES.glob("*/contract.yaml")):
        text = path.read_text(encoding="utf-8")
        multi = path.parent.name in (
            "node_projection_swarm",
            "node_pr_landing_orchestrator",
        )
        if not multi and "\nchain_scenarios:" not in text:
            continue
        document = yaml.safe_load(text)
        topics = (
            document["event_bus"]["subscribe_topics"]
            if multi
            else [c["input"]["topic"] for c in document["chain_scenarios"]["cases"]]
        )
        pairs.extend((path.parent.name, topic) for topic in dict.fromkeys(topics))
    return pairs


def test_the_real_contracts_include_every_kind_this_compares() -> None:
    names = {name for name, _ in _real_contracts()}
    assert names >= {
        "node_golden_chain_sweep",
        "node_projection_work_ledger",
        "node_work_ledger_emit_effect",
        "node_projection_swarm",
        "node_pr_landing_orchestrator",
    }


@pytest.mark.parametrize(("name", "topic"), _real_contracts())
def test_a_real_contract_is_routed_as_the_runtime_routes_it(
    name: str, topic: str
) -> None:
    path = _NODES / name / "contract.yaml"
    assert len(_runtime_claimants(path, topic)) == 1
    _assert_same_choice(path, topic)


@pytest.mark.parametrize(
    "routes",
    [
        [route("HandlerOpened"), _elsewhere("HandlerFanout")],
        [_elsewhere("HandlerFanout"), route("HandlerOpened")],
        [_untopiced("HandlerOpened"), _untopiced("HandlerFanout")],
        [_elsewhere("HandlerFanout"), _elsewhere("HandlerOpened", READ)],
        [
            _elsewhere("HandlerFanout"),
            _elsewhere("HandlerWrongStamp", READ),
            route("HandlerOpened"),
        ],
        [
            _untopiced("HandlerFanout"),
            _elsewhere("HandlerWrongStamp"),
            route("HandlerOpened"),
        ],
        [
            {**_untopiced("HandlerOpened"), "event_type": "fixture.open"},
            _elsewhere("HandlerFanout"),
        ],
    ],
)
def test_a_planted_contract_is_routed_as_the_runtime_routes_it(
    tmp_path: Path, routes: list[dict[str, object]]
) -> None:
    _assert_same_choice(_opened_case(tmp_path, routes).contract_path, IN)


_MODEL = {"module": MODULE, "name": "ModelFixtureOpen"}


@pytest.mark.parametrize(
    "routes",
    [
        [{**_untopiced("HandlerOpened"), "event_model": _MODEL}],
        [
            {**_untopiced("HandlerOpened"), "event_model": _MODEL},
            {**_untopiced("HandlerFanout"), "event_model": _MODEL},
        ],
        [
            {**_untopiced("HandlerOpened"), "event_model": _MODEL},
            _untopiced("HandlerFanout"),
        ],
        [
            {**_untopiced("HandlerOpened"), "event_type": "fixture.open"},
            {**_untopiced("HandlerFanout"), "event_type": READ},
        ],
        [
            _elsewhere("HandlerOpened", IN),
            _elsewhere("HandlerFanout", READ),
            _elsewhere("HandlerWrongStamp"),
        ],
    ],
    ids=["sole", "two-typed", "typed-and-bare", "event-type", "by-topic"],
)
def test_two_subscribed_topics_are_assigned_as_the_runtime_assigns_them(
    tmp_path: Path, routes: list[dict[str, object]]
) -> None:
    path = tmp_path / "contract.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "name": "node_planted_route",
                "event_bus": {"subscribe_topics": [IN, READ]},
                "handler_routing": {"handlers": routes},
            }
        ),
        encoding="utf-8",
    )
    for topic in (IN, READ, STAMPED):
        _assert_same_choice(path, topic)
