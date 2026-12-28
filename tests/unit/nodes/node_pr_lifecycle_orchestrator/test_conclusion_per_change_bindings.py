# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A round that cannot resolve one of its three providers does not begin.

Each provider is missing on its own. The run ends FAILED with the reason
``merged_state_unreadable``: no merge call, no clean-up, no ledger conclusion.
"""

from __future__ import annotations

import importlib
import inspect
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.nodes.pr_ledger_native import EnumPrLedgerConclusion
from tests.helpers.pr_sweep_conclusion_world import (
    REPO,
    Change,
    RealOrchestrator,
    World,
    result_file,
)

pytestmark = pytest.mark.unit

REASON = "merged_state_unreadable"
PROTOCOLS = (
    ("protocol_pr_sweep_merged_reader", "ProtocolPrSweepMergedReader"),
    ("protocol_pr_sweep_batched_read", "ProtocolPrSweepBatchedRead"),
    ("protocol_pr_sweep_conclusion", "ProtocolPrSweepConclusion"),
)


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path))
    return tmp_path


def _container_without(world: World, missing: str | None) -> ModelONEXContainer:
    """The registered providers, minus the one named."""
    plugin = importlib.import_module(
        "omnimarket.nodes.node_pr_lifecycle_orchestrator.plugin"
    )
    full = ModelONEXContainer()
    run_coro_sync(plugin.register_pr_sweep_providers(full, merged_reader=world.reader))
    partial = ModelONEXContainer()
    for module_name, class_name in PROTOCOLS:
        if class_name == missing:
            continue
        protocol: type[Any] = getattr(
            importlib.import_module(f"omnimarket.protocols.{module_name}"), class_name
        )
        run_coro_sync(
            partial.service_registry.register_instance(
                protocol, full.get_service(protocol)
            )
        )
    return partial


def _build(world: World, missing: str | None) -> Any:
    # Code from before the change takes no container; it then runs as it is and
    # fails on what it does with the round.
    if "container" not in inspect.signature(RealOrchestrator.__init__).parameters:
        return world.build()
    return world.build(container=_container_without(world, missing))


@pytest.mark.parametrize("missing", [name for _, name in PROTOCOLS])
async def test_a_missing_binding_ends_the_run_before_anything_is_merged(
    missing: str, state_dir: Path
) -> None:
    world = World([Change(1), Change(2)])
    orchestrator = _build(world, missing)
    command = world.command()

    result = await orchestrator.handle(command)

    assert world.trace.merge_calls == [], "a merge call was made"
    assert world.trace.prunes == [], "a clean-up was offered"
    concluded = [
        (e.repo, e.pr_number, e.conclusion)
        for e in orchestrator.ledger(command.run_id).entries
        if e.conclusion not in (None, EnumPrLedgerConclusion.PENDING)
    ]
    assert concluded == [], "the ledger holds a conclusion"
    assert result.prs_merged == 0
    assert result.final_state == "FAILED"
    assert REASON in (result.error_message or "")
    persisted = result_file(state_dir, command.run_id)
    assert persisted["final_state"] == "FAILED"
    assert persisted["prs_merged"] == 0
    assert REASON in (persisted["error_message"] or "")


async def test_the_same_round_with_all_three_bindings_concludes(
    state_dir: Path,
) -> None:
    world = World([Change(1)])
    orchestrator = _build(world, None)
    command = world.command()

    result = await orchestrator.handle(command)

    assert world.trace.merge_calls == [(REPO, 1)]
    assert world.trace.prunes == [(REPO, 1)]
    assert result.prs_merged == 1
    assert REASON not in (result.error_message or "")
