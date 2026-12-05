# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every ``kind: harness`` rung the routing overlay declares is reached by a pin on the injected port (OMN-26766).

Exemplar: tests/unit/delegation/test_harness_pin_on_injected_port_omn19998.py (one rung, Claude medium).
The overlay declares the codex, GLM and Claude rungs; a pin to any of them must publish on the
harness-execute topic and never reach the injected port.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_pin_dispatch import (
    HarnessPinDispatchPort,
)
from tests.unit.delegation.harness_support_omn26219 import load_overlay
from tests.unit.delegation.test_harness_execute_producer_omn26220 import (
    HARNESS_COMMAND_TOPIC,
    LoopbackBus,
    accepted,
)
from tests.unit.delegation.test_harness_pin_on_injected_port_omn19998 import (
    InjectedBusPort,
    _call,
)

pytestmark = pytest.mark.unit

DECLARED_RUNGS = sorted(b.backend_id for b in load_overlay().harness_backends)


def test_the_overlay_declares_the_codex_glm_and_claude_rungs() -> None:
    assert "harness-codex" in DECLARED_RUNGS
    assert any(r.startswith("harness-claude-glm") for r in DECLARED_RUNGS)
    for tier in ("haiku", "sonnet", "opus"):
        assert f"harness-claude-{tier}" in DECLARED_RUNGS


@pytest.mark.parametrize("backend_id", DECLARED_RUNGS)
async def test_a_pin_to_each_declared_rung_goes_to_the_harness_topic(
    backend_id: str,
) -> None:
    bus = LoopbackBus(accepted)
    inner = InjectedBusPort(bus)
    port = HarnessPinDispatchPort(
        inner=inner, event_bus=bus, harness_overlay=load_overlay()
    )

    await _call(port, backend_id)

    assert [topic for topic, _ in bus.published] == [HARNESS_COMMAND_TOPIC]
    assert inner.calls == []


@pytest.mark.parametrize("backend_id", DECLARED_RUNGS)
async def test_known_bad_the_bare_injected_port_never_reaches_the_harness_topic(
    backend_id: str,
) -> None:
    """The control: the runtime's own port, unwrapped, sends every pin down its generic path."""
    bus = LoopbackBus(accepted)
    inner = InjectedBusPort(bus)

    await _call(inner, backend_id)

    assert bus.published == []
    assert [c["backend_id"] for c in inner.calls] == [backend_id]
