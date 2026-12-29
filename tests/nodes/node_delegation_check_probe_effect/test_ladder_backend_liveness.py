# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every local backend of the responder ladder is asked whether it answers, and the run records who served (OMN-23172).

From 2026-11-26 22:41Z the dev gateway's local backends pointed at an address with no server; traffic fell back to OpenRouter and
the checks read 10 of 10 because none asked whether the chosen backend answered. Known good: a ladder whose local address
answers passes. Known bad: a ladder with a dead local address fails the run, with that address named, even when the receipt
agrees with the chain's fallback pick.

OMN-18925: the node's contract declares which checks carry the liveness clauses (C13, C14, C15). C16, C28 and C30 ask the
chain which tier serves, and are judged on their own clauses; a silent local backend turns C15 red, not them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from _gateway_fake import FakeClock, FakeGateway

from omnimarket.handlers.routing.delegation_check_responder_chain import (
    ModelResponderReading,
)
from omnimarket.models.overlay_documents.model_delegation_check_responders_overlay import (
    ModelDelegationCheckResponder,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.adapter_delegation_check import (
    AbsentCustomerMachine,
    InMemoryCheckPublisher,
    InMemoryResponderReader,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.gateway_checks import (
    GatewayRunSettings,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.handler_delegation_check_probe import (
    HandlerDelegationCheckProbe,
    contract_topics,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    CheckId,
    EnumCheckVerdict,
    ModelDelegationCheckRequest,
)

LIVE = "http://127.0.0.12:8000"
DEAD = "http://198.51.100.7:8000"
CONTRACT = (
    Path(__file__).parents[3]
    / "src/omnimarket/nodes/node_delegation_check_probe_effect/contract.yaml"
)
_CLOCK = FakeClock()


def _chain(*bases: str) -> tuple[ModelDelegationCheckResponder, ...]:
    return (
        *(ModelDelegationCheckResponder(tier="local", base_url=b) for b in bases),
        ModelDelegationCheckResponder(tier="openrouter"),
        ModelDelegationCheckResponder(tier="claude"),
    )


def _run(check: CheckId, live: set[str], chain: tuple[Any, ...], provider: str) -> Any:
    gateway = FakeGateway()
    gateway.chosen_provider = provider
    readings = {
        b: ModelResponderReading(
            base_url=b,
            answered=b in live,
            served_model="m" if b in live else None,
            n_ctx=4096 if b in live else None,
        )
        for b in (r.base_url for r in chain if r.base_url)
    }
    handler = HandlerDelegationCheckProbe(
        responders=chain,
        reader=InMemoryResponderReader(readings),
        machine=AbsentCustomerMachine("none"),
        publisher=InMemoryCheckPublisher(),
        topic=contract_topics()[0],
        gateway=gateway,
        gateway_settings=GatewayRunSettings(run_budget_s=5.0, poll_interval_s=0.0),
        sleep=_CLOCK.sleep,
        monotonic=_CLOCK.monotonic,
    )
    receipt_provider = provider

    answer = gateway._answer

    def replace(method: str, path: str, auth: str, body: Any) -> Any:
        from omnimarket.nodes.node_delegation_check_probe_effect.models.model_gateway_check import (
            ModelGatewayObservation,
        )

        observed = answer(method, path, auth, body)
        if (
            "/receipt" in path
            and observed.status == 200
            and isinstance(observed.body, dict)
            and observed.body.get("provider") is not None
        ):
            return ModelGatewayObservation(
                status=200, body={**observed.body, "provider": receipt_provider}
            )
        return None

    gateway.override = replace
    return handler.handle(
        ModelDelegationCheckRequest(correlation_id="t", check_id=check)
    )


def test_known_good_live_ladder_passes_and_names_each_backend() -> None:
    result = _run("C15", {LIVE}, _chain(LIVE), "local")
    assert result.verdict is EnumCheckVerdict.PASS
    assert {c.name: c.ok for c in result.clauses}[
        f"gateway_ladder_backend_alive[{LIVE}]"
    ]


def test_known_bad_dead_address_fails_even_when_openrouter_served() -> None:
    # The incident: the local address has no server, OpenRouter answered, the receipt agrees with the fallback pick.
    result = _run("C15", set(), _chain(DEAD), "openrouter")
    assert result.verdict is EnumCheckVerdict.FAIL
    failed = [c for c in result.clauses if not c.ok]
    assert [c.name for c in failed] == [f"gateway_ladder_backend_alive[{DEAD}]"]
    assert DEAD in failed[0].detail


@pytest.mark.parametrize("check", ["C16", "C28", "C30"])
def test_a_dead_backend_does_not_fail_a_check_that_does_not_carry_the_clause(
    check: CheckId,
) -> None:
    result = _run(check, set(), _chain(DEAD), "openrouter")
    assert result.verdict is EnumCheckVerdict.PASS
    assert not [
        c for c in result.clauses if c.name.startswith("gateway_ladder_backend_alive")
    ]


@pytest.mark.parametrize("check", ["C13", "C14"])
def test_the_customer_local_checks_still_carry_the_clause(check: CheckId) -> None:
    result = _run(check, {LIVE}, _chain(LIVE, DEAD), "local")
    named = {c.name: c.ok for c in result.clauses}
    assert named[f"gateway_ladder_backend_alive[{DEAD}]"] is False


def test_the_contract_declares_the_checks_that_carry_the_clause() -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["ladder_liveness"] == {"checks": ["C13", "C14", "C15"]}


def test_every_local_backend_is_asked_not_only_the_chosen_one() -> None:
    result = _run("C15", {LIVE}, _chain(LIVE, DEAD), "local")
    assert result.verdict is EnumCheckVerdict.FAIL
    named = {c.name: c.ok for c in result.clauses}
    assert named[f"gateway_ladder_backend_alive[{LIVE}]"] is True
    assert named[f"gateway_ladder_backend_alive[{DEAD}]"] is False


def test_the_run_records_which_backend_served_the_request() -> None:
    result = _run("C15", {LIVE}, _chain(LIVE), "local")
    assert result.served_by is not None
    assert result.served_by.startswith("local")
    fallback = _run("C15", set(), _chain(DEAD), "openrouter")
    assert fallback.served_by is not None
    assert fallback.served_by.startswith("openrouter")
