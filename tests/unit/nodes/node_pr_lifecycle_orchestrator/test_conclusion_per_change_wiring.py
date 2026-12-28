# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The roads on which the sweep gets its three providers (OMN-28672).

The plugin entry, the plugin class, the runtime's own construction road, the
command line, the consumer and the merge sweep planning run.
"""

from __future__ import annotations

import importlib
import inspect
from importlib.metadata import entry_points
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.models.resolver.model_handler_resolver_context import (
    ModelHandlerResolverContext,
)
from omnibase_core.services.service_handler_resolver import ServiceHandlerResolver
from omnibase_infra.runtime.auto_wiring import handler_wiring
from pydantic import SecretStr

from omnimarket.nodes.node_pr_lifecycle_orchestrator import plugin
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers import (
    handler_pr_lifecycle_orchestrator as orchestrator_module,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers import (
    handler_pr_node_states_live as live_reader_module,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.handlers.handler_pr_node_states_live import (
    HandlerPrNodeStatesLive,
)
from omnimarket.protocols.protocol_pr_sweep_batched_read import (
    ProtocolPrSweepBatchedRead,
)
from omnimarket.protocols.protocol_pr_sweep_conclusion import (
    ProtocolPrSweepConclusion,
)
from omnimarket.protocols.protocol_pr_sweep_merged_reader import (
    ProtocolPrSweepMergedReader,
)
from tests.helpers.pr_sweep_conclusion_world import Bus, Change, World

pytestmark = pytest.mark.unit

HandlerCls = orchestrator_module.HandlerPrLifecycleOrchestrator
PROTOCOLS: tuple[type[object], ...] = (
    ProtocolPrSweepMergedReader,
    ProtocolPrSweepBatchedRead,
    ProtocolPrSweepConclusion,
)


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path))
    return tmp_path


async def _resolved(container: ModelONEXContainer) -> list[object]:
    return [await container.get_service_async(key) for key in PROTOCOLS]


async def _assert_live(container: ModelONEXContainer) -> None:
    reader, _, _ = await _resolved(container)
    assert type(reader) is HandlerPrNodeStatesLive


def _plugin_from_entry_point() -> Any:
    found = [
        entry
        for entry in entry_points(group="onex.domain_plugins")
        if entry.name == "pr_sweep_providers"
    ]
    assert len(found) == 1, "the plugin entry is missing"
    return found[0].load()()


async def _through_the_plugin() -> ModelONEXContainer:
    container = ModelONEXContainer()
    loaded = _plugin_from_entry_point()
    assert loaded.should_activate(SimpleNamespace(container=container))
    answer = await loaded.wire_handlers(SimpleNamespace(container=container))
    assert answer.success
    return container


async def test_the_plugin_entry_registers_all_three_with_the_live_reader() -> None:
    container = await _through_the_plugin()
    await _assert_live(container)


def _resolve_as_the_runtime_does(
    container: ModelONEXContainer, event_bus: object
) -> Any:
    name = HandlerCls.__name__
    assert not handler_wiring._should_skip_sync_container_resolution(HandlerCls)
    materialized = handler_wiring._materialize_known_handler_dependencies(
        handler_name=name,
        handler_cls=HandlerCls,
        materialized_explicit_dependencies=None,
        event_bus=event_bus,
        container=container,
        ownership_query=None,
    )
    assert materialized is not None
    resolution = ServiceHandlerResolver().resolve(
        ModelHandlerResolverContext(
            handler_cls=HandlerCls,
            handler_module=HandlerCls.__module__,
            handler_name=name,
            contract_name="node_pr_lifecycle_orchestrator",
            node_name="node_pr_lifecycle_orchestrator",
            materialized_explicit_dependencies=materialized,
            event_bus=event_bus,
            container=container,
        )
    )
    return resolution.handler_instance


async def test_the_runtime_road_gives_the_handler_the_live_reader() -> None:
    container = await _through_the_plugin()
    handler = _resolve_as_the_runtime_does(container, Bus())
    await _assert_live(handler._container)


async def test_the_runtime_road_without_the_plugin_merges_nothing(
    state_dir: Path,
) -> None:
    world = World([Change(1)])
    handler = _resolve_as_the_runtime_does(ModelONEXContainer(), Bus())
    handler._merge = world.merge_stand_in
    result = await handler.handle(world.command())
    assert result.final_state == "FAILED"
    assert "merged_state_unreadable" in (result.error_message or "")
    assert world.trace.merge_calls == []


@pytest.mark.parametrize("omitted", ["event_bus", "container"])
def test_each_required_argument_is_required_by_itself(omitted: str) -> None:
    parameter = inspect.signature(HandlerCls.__init__).parameters[omitted]
    assert parameter.default is inspect.Parameter.empty
    given: dict[str, Any] = {"event_bus": Bus(), "container": ModelONEXContainer()}
    del given[omitted]
    with pytest.raises(TypeError, match=omitted):
        HandlerCls(**given)


class _CapturedError(Exception):
    pass


def _capturing(seen: list[ModelONEXContainer]) -> Any:
    class Capture:
        def __init__(self, **kwargs: Any) -> None:
            seen.append(kwargs["container"])

        async def handle(self, command: object) -> Any:
            raise _CapturedError

    return Capture


async def test_the_command_line_builds_the_live_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entry = importlib.import_module(
        "omnimarket.nodes.node_pr_lifecycle_orchestrator.__main__"
    )
    seen: list[ModelONEXContainer] = []
    monkeypatch.setattr(entry, "HandlerPrLifecycleOrchestrator", _capturing(seen))
    with pytest.raises(_CapturedError):
        await entry._run(World([Change(1)]).command())
    assert len(seen) == 1
    await _assert_live(seen[0])


async def test_the_consumer_builds_the_live_container(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    consumer = importlib.import_module(
        "omnimarket.nodes.node_pr_lifecycle_orchestrator.consumer"
    )
    seen: list[ModelONEXContainer] = []
    monkeypatch.setattr(
        orchestrator_module, "HandlerPrLifecycleOrchestrator", _capturing(seen)
    )
    command = consumer._parse_command({"run_id": "wiring-consumer"})
    with pytest.raises(_CapturedError):
        await consumer._invoke_pr_lifecycle(command)
    assert len(seen) == 1
    await _assert_live(seen[0])


def test_a_planning_run_orders_and_asks_the_reader_nothing(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    compute = importlib.import_module(
        "omnimarket.nodes.node_merge_sweep_compute.handlers.handler_merge_sweep"
    )
    asked: list[object] = []
    real_register = plugin.register_pr_sweep_providers

    async def watched(
        container: ModelONEXContainer, *, merged_reader: ProtocolPrSweepMergedReader
    ) -> None:
        class Watched:
            def read_states(self, node_ids: Any) -> Any:
                asked.append(node_ids)
                return merged_reader.read_states(node_ids)

        await real_register(container, merged_reader=Watched())

    monkeypatch.setattr(plugin, "register_pr_sweep_providers", watched)
    monkeypatch.setattr(
        HandlerCls,
        "_collect_org_wide_open_prs",
        lambda *_: SimpleNamespace(
            sweep_done=True, open_count=0, remainders=(), query_failed=False
        ),
    )
    monkeypatch.setattr(HandlerCls, "_enumerate_repos", lambda *_: ())

    async def arm_every_change(self: object, **kwargs: Any) -> Any:
        # The real gate withholds a planning record (report only), which leaves
        # the flat input order; the ordering is only visible when it arms.
        return orchestrator_module.EnumArmDecision.ARM

    monkeypatch.setattr(HandlerCls, "_evaluate_arm_gate", arm_every_change)
    prs = [
        compute.ModelPRInfo(
            number=number,
            title=f"change {number}",
            repo="acme/widgets",
            mergeable="MERGEABLE",
            merge_state_status="CLEAN",
            review_decision="APPROVED",
        )
        for number in (3, 1, 2)
    ]
    answer = compute.NodeMergeSweep().handle(
        compute.ModelMergeSweepRequest(prs=prs, use_lifecycle_ordering=True)
    )
    assert [c.pr.number for c in answer.classified] == [1, 2, 3]
    assert asked == []


def test_the_live_reader_asks_for_the_reader_identity_of_the_declared_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[str, str | None]] = []
    tokens: list[str] = []

    class _Credential:
        token = SecretStr("example-value")

    class _Reader:
        def __init__(self, token: str) -> None:
            tokens.append(token)

        def read_states(self, node_ids: object) -> dict[str, object]:
            return {}

    def _credential(path: object, operation: str, *, repo: str | None) -> _Credential:
        asked.append((operation, repo))
        return _Credential()

    monkeypatch.setattr(live_reader_module, "github_credential", _credential)
    monkeypatch.setattr(live_reader_module, "GithubGraphqlNodeStatesReader", _Reader)

    live_reader_module.HandlerPrNodeStatesLive().read_states(["N1"])

    assert asked == [("read_node_states", "OmniNode-ai/*")]
    assert tokens == ["example-value"]
