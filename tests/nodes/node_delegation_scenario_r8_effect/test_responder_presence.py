# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The responder probe the scheduled R8 and R9 runs wait on: every node they send to must have a consumer."""

from __future__ import annotations

from contextlib import asynccontextmanager
from uuid import UUID

import pytest

from omnimarket.models.model_delegation_scenario_settings import (
    ModelScenarioTenantReadOverlay,
)
from omnimarket.models.scm.model_scm_consumer_evidence import ModelScmConsumerEvidence
from omnimarket.nodes.node_delegation_scenario_r8_effect.handlers import (
    adapter_r8_bus_request,
)

SAVINGS = "omnimarket.nodes.node_tenant_savings_read_effect"
DELEGATIONS = "omnimarket.nodes.node_tenant_delegations_read_effect"
SAVINGS_TOPIC = "onex.cmd.omnimarket.tenant-savings-read-requested.v1"

pytestmark = pytest.mark.unit


def _overlay() -> ModelScenarioTenantReadOverlay:
    return ModelScenarioTenantReadOverlay(
        bus="kafka",
        bus_lane="dev",
        probe_tenant_id=UUID("10cf332a-b36f-4e17-8c80-239ebe66bbeb"),
        timeout_seconds=60,
    )


def _probe(monkeypatch, reasons: dict[str, str]):
    """The probe over a bus whose consumer evidence per command topic is ``reasons`` (default: a consumer is present)."""

    @asynccontextmanager
    async def open_bus(_options):
        yield object()

    async def evidence(_bus, node_name: str, command_topic: str):
        assert node_name.startswith("node_tenant_")
        return ModelScmConsumerEvidence(
            reason=reasons.get(command_topic, "consumer_present_no_terminal"),
            command_topic=command_topic,
        )

    monkeypatch.setattr(adapter_r8_bus_request, "_open_bus", open_bus)
    monkeypatch.setattr(adapter_r8_bus_request, "diagnose_scm_timeout", evidence)
    return adapter_r8_bus_request.build_responder_probe(
        _overlay(),
        nodes=(SAVINGS, DELEGATIONS),
        workspace_env="ONEX_WORKSPACE_CONFIG_ROOT",
        environment={},
    )


def test_probe_is_true_when_every_node_has_a_consumer(monkeypatch) -> None:
    assert _probe(monkeypatch, {})() is True


def test_probe_is_false_when_one_node_has_no_consumer(monkeypatch) -> None:
    """The positive control: the savings read with an empty consumer group reads as not present."""
    assert _probe(monkeypatch, {SAVINGS_TOPIC: "no_consumer_for_topic"})() is False


def test_probe_never_blocks_on_evidence_it_could_not_read(monkeypatch) -> None:
    probe = _probe(monkeypatch, {SAVINGS_TOPIC: "consumer_evidence_unreadable"})
    assert probe() is True


def test_probe_is_false_while_a_consumer_group_is_rebalancing(monkeypatch) -> None:
    """A runtime that is joining or leaving its group answers nothing: the run holds back for it (h053, 2026-12-09)."""
    assert _probe(monkeypatch, {SAVINGS_TOPIC: "consumer_group_rebalancing"})() is False
