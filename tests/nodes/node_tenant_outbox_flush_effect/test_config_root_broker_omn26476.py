# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev runtime mounts the lane declaration but exports no workspace config root: the flush's producer reads the overlay's.

Read on dev (h201, 2026-11-28): the overlay loads and the store answers, but resolving the broker inside the runtime raised
"the lane declaration config/lab/ci_bus_lanes.yaml does not exist", so every flush pass would fail its publish.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.bus_binding.node_broker import NodeBrokerResolutionError
from omnimarket.nodes.node_tenant_outbox_flush_effect import overlay as overlay_module
from omnimarket.nodes.node_tenant_outbox_flush_effect.overlay import (
    ModelTenantOutboxFlushOverlay,
    build_flush,
)

pytestmark = pytest.mark.unit

CONFIG_ROOT_ENV = "ONEX_WORKSPACE_CONFIG_ROOT"
MOUNTED_ROOT = "/etc/onex/workspace-config"
EXAMPLE = Path(overlay_module.__file__).with_name("overlay.example.yaml")


def _overlay(root: str | None) -> ModelTenantOutboxFlushOverlay:
    document = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    document.pop("workspace_config_root", None)
    if root is not None:
        document["workspace_config_root"] = root
    return ModelTenantOutboxFlushOverlay.model_validate(document)


class _Seen:
    def __init__(self) -> None:
        self.roots: list[str | None] = []


@pytest.fixture
def seen(monkeypatch: pytest.MonkeyPatch) -> _Seen:
    """A resolver that, like the real one, finds the lane declaration only when a config root is named."""
    record = _Seen()

    def resolve(node: str) -> SimpleNamespace:
        root = os.environ.get(CONFIG_ROOT_ENV)
        record.roots.append(root)
        if not root:
            raise NodeBrokerResolutionError(
                "the lane 'dev' is not usable: the lane declaration config/lab/ci_bus_lanes.yaml does not exist"
            )
        return SimpleNamespace(
            bootstrap_servers="broker.example:9092",
            security_protocol="PLAINTEXT",
            sasl_mechanism=None,
            sasl_username=None,
            sasl_password=None,
        )

    monkeypatch.setattr(
        "omnimarket.handlers.bus_binding.node_broker.resolve_dialable_broker", resolve
    )
    return record


async def _producer(overlay: ModelTenantOutboxFlushOverlay) -> object:
    handler, _closers = build_flush(overlay, topic="onex.tenant.events")
    _store, publisher = handler.ports()
    return await publisher._factory()


@pytest.mark.asyncio
async def test_the_overlay_root_is_named_while_the_broker_resolves_and_the_environment_is_restored(
    monkeypatch: pytest.MonkeyPatch, seen: _Seen
) -> None:
    monkeypatch.delenv(CONFIG_ROOT_ENV, raising=False)
    producer = await _producer(_overlay(MOUNTED_ROOT))
    assert producer is not None
    assert seen.roots == [MOUNTED_ROOT]
    assert CONFIG_ROOT_ENV not in os.environ


@pytest.mark.asyncio
async def test_a_root_the_environment_already_names_wins_and_is_kept(
    monkeypatch: pytest.MonkeyPatch, seen: _Seen
) -> None:
    monkeypatch.setenv(CONFIG_ROOT_ENV, "/srv/operator-root")
    await _producer(_overlay(MOUNTED_ROOT))
    assert seen.roots == ["/srv/operator-root"]
    assert os.environ[CONFIG_ROOT_ENV] == "/srv/operator-root"


@pytest.mark.asyncio
async def test_no_overlay_root_and_no_environment_root_still_refuses_by_name(
    monkeypatch: pytest.MonkeyPatch, seen: _Seen
) -> None:
    monkeypatch.delenv(CONFIG_ROOT_ENV, raising=False)
    with pytest.raises(NodeBrokerResolutionError, match=r"ci_bus_lanes\.yaml"):
        await _producer(_overlay(None))
    assert CONFIG_ROOT_ENV not in os.environ


def test_the_config_root_is_optional_absolute_and_in_the_example_overlay() -> None:
    assert _overlay(None).workspace_config_root is None
    assert _overlay(MOUNTED_ROOT).workspace_config_root == MOUNTED_ROOT
    with pytest.raises(ValidationError, match="workspace_config_root"):
        _overlay("relative/root")
    example = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    assert example["workspace_config_root"] == "/etc/example/workspace-config"


@pytest.mark.asyncio
async def test_a_build_pass_names_its_sha_and_outcome_in_the_log_even_when_it_flushes_nothing(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from omnimarket.nodes.node_tenant_outbox_flush_effect.handlers.handler_tenant_outbox_flush import (
        HandlerTenantOutboxFlushOnBuild,
    )
    from omnimarket.nodes.node_tenant_outbox_flush_effect.models.model_tenant_outbox_flush import (
        ModelRebuildCompletedObserved,
    )

    handler = HandlerTenantOutboxFlushOnBuild()
    with caplog.at_level(logging.INFO):
        await handler.handle(
            ModelRebuildCompletedObserved(
                git_sha="3dbc79de", runtime_lane="dev", status="failed"
            )
        )
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "3dbc79de" in text
    assert "the build did not succeed" in text
