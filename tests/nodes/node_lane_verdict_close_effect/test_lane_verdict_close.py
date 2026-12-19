# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane verdict close: the controller's close rule over a lane's superseded TERMINAL (OMN-27913)."""

from __future__ import annotations

from omnimarket.nodes.node_lane_verdict_close_effect.handlers.handler_lane_verdict_close import (
    HandlerLaneVerdictClose,
)
from omnimarket.nodes.node_lane_verdict_close_effect.models import ModelPrLive
from tests.nodes.node_lane_verdict_close_effect.support import (
    SHA_A,
    SHA_B,
    FakePrs,
    FakeWrites,
    claim,
    command,
    container_of,
    ledger,
    merged,
    open_pr,
    terminal,
)

PR = "omnibase_infra#6793"
KEY = "omninode-ai/omnibase_infra#6793"


def run(lines, prs, writes=None, led=None):
    led = led or ledger(*lines)
    writes = writes if writes is not None else FakeWrites()
    handler = HandlerLaneVerdictClose(container_of(led, FakePrs(prs), writes))
    result = handler.handle(command())
    return result, writes, led


def lines(superseded_by="omnibase_infra#6767", head=SHA_A):
    return [claim("lane-1", PR), terminal("lane-1", superseded_by, head)]


def test_close_when_superseder_merged() -> None:
    result, writes, led = run(
        lines(), {PR: open_pr(SHA_A), "omnibase_infra#6767": merged()}
    )
    assert writes.kinds() == ["claim", "comment", "close"]
    assert "superseded by the merged omnibase_infra#6767" in writes.calls[1][1]
    assert result.records[0].verdict == "close"
    assert len([x for x in led.lines if "| STATUS |" in x]) == 1


def test_close_when_net_diff_empty_and_superseder_open() -> None:
    result, writes, _ = run(
        lines(),
        {
            PR: open_pr(SHA_A, diff=False),
            "omnibase_infra#6767": ModelPrLive(state="OPEN", head=SHA_B),
        },
    )
    assert writes.kinds() == ["claim", "comment", "close"]
    assert result.records[0].verdict == "close"


def test_close_refused_when_head_moved() -> None:
    result, writes, led = run(
        lines(), {PR: open_pr(SHA_B), "omnibase_infra#6767": merged()}
    )
    assert writes.calls == []
    assert result.records[0].verdict == "refuse"
    assert "head moved" in result.records[0].reason
    assert any("verdict=refuse" in x and "head moved" in x for x in led.lines)


def test_close_refused_when_superseder_open_and_diff_not_empty() -> None:
    result, writes, _ = run(
        lines(),
        {
            PR: open_pr(SHA_A),
            "omnibase_infra#6767": ModelPrLive(state="OPEN", head=SHA_B),
        },
    )
    assert writes.calls == []
    assert "not merged" in result.records[0].reason


def test_close_refused_when_superseder_is_the_pr_itself() -> None:
    result, writes, _ = run(lines(superseded_by=PR), {PR: open_pr(SHA_A)})
    assert writes.calls == []
    assert "the PR itself" in result.records[0].reason


def test_close_refused_when_unreadable_and_nothing_recorded() -> None:
    result, writes, led = run(lines(), {PR: None})
    assert writes.calls == []
    assert result.records[0].verdict == "unreadable"
    assert not [x for x in led.lines if "| STATUS |" in x]


def test_close_ignores_terminal_without_pr_in_claim_or_other_outcome() -> None:
    result, writes, _ = run(
        [
            "2026-12-18T20:00:00Z | CLAIM | lane=lane-1 | ticket=OMN-1 | text",
            terminal("lane-1", "omnibase_infra#6767", SHA_A),
            claim("lane-2", PR),
            terminal("lane-2", "omnibase_infra#6767", SHA_A, outcome="done"),
        ],
        {PR: open_pr(SHA_A)},
    )
    assert result.records == ()
    assert writes.calls == []


def test_once_per_head_second_pass_writes_nothing_more() -> None:
    prs = {PR: open_pr(SHA_A), "omnibase_infra#6767": merged()}
    _, writes, led = run(lines(), prs)
    second, _, _ = run([], prs, writes=writes, led=led)
    assert writes.kinds() == ["claim", "comment", "close"]
    assert second.records[0].verdict == "already_judged"
    assert len([x for x in led.lines if "| STATUS |" in x]) == 1


def test_once_per_head_refusal_writes_one_status_row() -> None:
    prs = {PR: open_pr(SHA_B), "omnibase_infra#6767": merged()}
    _, writes, led = run(lines(), prs)
    run([], prs, writes=writes, led=led)
    assert len([x for x in led.lines if "verdict=refuse" in x]) == 1


def test_once_per_head_a_new_head_is_judged_again() -> None:
    prs = {PR: open_pr(SHA_A), "omnibase_infra#6767": merged()}
    _, writes, led = run(
        [claim("lane-1", PR), terminal("lane-1", "omnibase_infra#6767", SHA_B)],
        {PR: open_pr(SHA_A), "omnibase_infra#6767": merged()},
    )
    led.lines.append(
        terminal("lane-1", "omnibase_infra#6767", SHA_A, "2026-12-18T22:00:00Z")
    )
    run([], prs, writes=writes, led=led)
    assert len([x for x in led.lines if "| STATUS |" in x]) == 2


def test_close_resolves_its_ports_from_a_real_container() -> None:
    """A positive control for the runtime wiring: services registered on the real container are the ones found."""
    import asyncio

    from omnibase_core.container import ModelONEXContainer

    from omnimarket.nodes.node_lane_verdict_close_effect.models import (
        ProtocolPrLiveRead,
        ProtocolPrWrites,
    )
    from omnimarket.nodes.node_reading_writer_effect.protocols import (
        ProtocolLedgerRowSource,
        ProtocolReadingAppender,
    )

    led = ledger(*lines())
    writes = FakeWrites()
    container = ModelONEXContainer()
    registry = container.service_registry

    async def register() -> None:
        await registry.register_instance(ProtocolLedgerRowSource, led)
        await registry.register_instance(ProtocolReadingAppender, led)
        await registry.register_instance(
            ProtocolPrLiveRead,
            FakePrs({PR: open_pr(SHA_A), "omnibase_infra#6767": merged()}),
        )
        await registry.register_instance(ProtocolPrWrites, writes)

    asyncio.run(register())
    result = HandlerLaneVerdictClose(container).handle(command())
    assert result.records[0].verdict == "close"
    assert writes.kinds() == ["claim", "comment", "close"]
