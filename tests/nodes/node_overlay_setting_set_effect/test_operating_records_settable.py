# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Four operating records become settable through the setter handler (OMN-28283).

Exemplar followed: test_rsd_settings_omn28283.py (a set over the loopback store, then a read by the product's reader).
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

import omnimarket
from omnimarket.models.overlay_documents.model_concord_row_publish_overlay import (
    ModelConcordRowPublishOverlay,
)
from omnimarket.nodes.node_claude_token_pool_effect.runtime_claude_token_pool import (
    load_overlay as load_pool,
)
from omnimarket.nodes.node_concord_row_publish_effect.runtime_concord_row_publish import (
    load_settings as load_row_publish,
)
from omnimarket.nodes.node_host_drain_effect.overlay import load_overlay as load_drain
from omnimarket.nodes.node_host_observability_install_effect.handlers.handler_observability_install import (
    HandlerObservabilityInstall,
)
from omnimarket.nodes.node_merged_change_reading_effect.runtime_merged_change_reading import (
    build_sources,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read import (
    contract_config,
    declared_lines,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlaySettingSetRefusedError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

RUNNERS = "merged_change_runners"
POOL = "node_claude_token_pool_effect"
DRAIN = "node_host_drain_effect"
OBSERVABILITY = "node_host_observability_install_effect"


def _request(overlay_id: str, key: str, value: Any) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay_id, "key": key, "value": value, "actor": ACTOR}
    )


def _example(node: str) -> dict[str, Any]:
    path = Path(omnimarket.__file__).parent / "nodes" / node / "overlay.example.yaml"
    loaded: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return loaded


def _runners() -> dict[str, Any]:
    return {
        "manifest_url": "http://127.0.0.1:8085/v1/introspection/manifest",
        "unit_hosts": [{"host": "host-a", "ssh_host_env": "EXAMPLE_SSH_A"}],
        "store_checkouts": [{"repo": "example-store", "path": "/srv/store/example"}],
        "runners": [
            {
                "repo": "omnimarket",
                "number": 11,
                "kind": "host_unit",
                "unit": "u.service",
                "host": "host-a",
            },
            {
                "repo": "omnimarket",
                "number": 12,
                "kind": "route",
                "nodes": ["node_b"],
                "no_caller": True,
            },
        ],
    }


def _document(overlay_id: str) -> dict[str, Any]:
    return _runners() if overlay_id == RUNNERS else _example(overlay_id)


def _wired(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    """The handler and its bus; the product readers ask the same in-memory store."""
    handler, bus, loop = build({})
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.declared_source.resolve_declared_overlay_store",
        lambda *_a, **_k: loop,
    )
    return handler, bus


async def test_operating_records_runners_are_read_by_both_readers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    handler, _bus = _wired(monkeypatch)
    await handler.handle(_request(RUNNERS, "document", _runners()))
    env = {"HOME": str(tmp_path), "OMNI_HOME": str(tmp_path)}
    now = datetime(2026, 1, 1, tzinfo=UTC)
    rows = build_sources(env, now, home=tmp_path).read_runners()
    assert [(r.repo, r.number) for r in rows] == [
        ("omnimarket", 11),
        ("omnimarket", 12),
    ]
    lines = declared_lines(contract_config(), {"HOME": str(tmp_path)})
    assert [line.key for line in lines.runners] == ["omnimarket#11", "omnimarket#12"]


async def test_operating_records_token_pool_is_read_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus = _wired(monkeypatch)
    document = _example(POOL)
    document["schedule"]["interval_seconds"] = 417
    await handler.handle(_request(POOL, "document", document))
    assert load_pool().schedule.interval_seconds == 417


async def test_operating_records_host_drain_is_read_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus = _wired(monkeypatch)
    document = _example(DRAIN)
    document["drain"]["default_ttl_seconds"] = 517
    await handler.handle(_request(DRAIN, "document", document))
    assert load_drain({}).drain.default_ttl_seconds == 517


async def test_operating_records_observability_is_read_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus = _wired(monkeypatch)
    document = _example(OBSERVABILITY)
    document["alerts"]["disk_percent"] = 61
    await handler.handle(_request(OBSERVABILITY, "document", document))
    overlay = HandlerObservabilityInstall(environ={})._overlay("")
    assert overlay.alerts.disk_percent == 61


def _unknown_key(document: dict[str, Any]) -> None:
    document["no_such_key"] = 1


def _no_runners(document: dict[str, Any]) -> None:
    document["runners"] = []


def _one_change_twice(document: dict[str, Any]) -> None:
    document["runners"].append(copy.deepcopy(document["runners"][0]))


def _no_pool_hosts(document: dict[str, Any]) -> None:
    document["hosts"] = []


def _default_above_max(document: dict[str, Any]) -> None:
    drain = document["drain"]
    drain["default_ttl_seconds"] = drain["max_ttl_seconds"] + 1


def _observer_is_no_target(document: dict[str, Any]) -> None:
    document["observer_host"] = "no-such-target"


@pytest.mark.parametrize(
    ("overlay_id", "spoil"),
    [
        (RUNNERS, _unknown_key),
        (RUNNERS, _no_runners),
        (RUNNERS, _one_change_twice),
        (POOL, _unknown_key),
        (POOL, _no_pool_hosts),
        (DRAIN, _unknown_key),
        (DRAIN, _default_above_max),
        (OBSERVABILITY, _unknown_key),
        (OBSERVABILITY, _observer_is_no_target),
    ],
)
async def test_operating_records_wrong_document_is_refused(
    overlay_id: str, spoil: Any
) -> None:
    handler, bus, _loop = build({})
    document = _document(overlay_id)
    spoil(document)
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(overlay_id, "document", document))
    assert bus.published == []


async def test_operating_records_one_key_of_the_token_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus = _wired(monkeypatch)
    await handler.handle(_request(POOL, "document", _example(POOL)))
    spread = {"enabled": True, "in_use_longer_than_seconds": 127}
    await handler.handle(_request(POOL, "spread", spread))
    read = load_pool().spread
    assert read is not None
    assert read.in_use_longer_than_seconds == 127


async def test_operating_records_one_key_of_the_host_drain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus = _wired(monkeypatch)
    document = _example(DRAIN)
    await handler.handle(_request(DRAIN, "document", document))
    drain = {**document["drain"], "max_ttl_seconds": 180001}
    await handler.handle(_request(DRAIN, "drain", drain))
    assert load_drain({}).drain.max_ttl_seconds == 180001


async def test_operating_records_one_key_of_observability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus = _wired(monkeypatch)
    document = _example(OBSERVABILITY)
    await handler.handle(_request(OBSERVABILITY, "document", document))
    alerts = {**document["alerts"], "inode_percent": 63}
    await handler.handle(_request(OBSERVABILITY, "alerts", alerts))
    overlay = HandlerObservabilityInstall(environ={})._overlay("")
    assert overlay.alerts.inode_percent == 63


@pytest.mark.parametrize(
    ("overlay_id", "key"),
    [
        (POOL, "spread"),
        (POOL, "steering"),
        (POOL, "limit_recheck"),
        (POOL, "revoke_recheck"),
        (DRAIN, "drain"),
        (DRAIN, "runner_stop"),
        (OBSERVABILITY, "alerts"),
        (OBSERVABILITY, "targets"),
    ],
)
async def test_operating_records_key_rows_need_a_held_document(
    overlay_id: str, key: str
) -> None:
    """Each key sets on a held document and is refused on an empty store."""
    value = _example(overlay_id)[key]
    handler, bus, _loop = build({})
    with pytest.raises(OverlaySettingSetRefusedError) as refused:
        await handler.handle(_request(overlay_id, key, value))
    assert "no record" in str(refused.value)
    assert bus.published == []
    await handler.handle(_request(overlay_id, "document", _example(overlay_id)))
    result = await handler.handle(_request(overlay_id, key, value))
    assert result.setting_path == key


async def test_unsettable_record_concord_row_publish_is_read_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, _bus, loop = build({})
    node = "node_concord_row_publish_effect"
    document = {
        "store_id": "example",
        "store_path": "/srv/example/store.db",
        "position_path": "/srv/example/position.jsonl",
    }
    await handler.handle(_request(node, "document", document))
    settings = await load_row_publish(None, loop)
    assert settings.store_id == "example"
    assert settings.bus == "kafka"


async def test_unsettable_record_concord_row_publish_wrong_document_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, bus = _wired(monkeypatch)
    with pytest.raises((OverlaySettingSetRefusedError, SettingValueInvalidError)):
        await handler.handle(
            _request("node_concord_row_publish_effect", "document", {"bus": "pigeon"})
        )
    assert not bus.published


@pytest.mark.parametrize(
    "document",
    [
        {"unknown_key": 1},
        {"store_id": ""},
        {"store_path": ""},
        {"position_path": ""},
        {"bus_lane": ""},
        {"kafka_bootstrap": ""},
        {"workspace_root": ""},
    ],
)
def test_unsettable_record_concord_row_publish_model_refuses(
    document: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        ModelConcordRowPublishOverlay.model_validate(document)


def test_unsettable_record_concord_row_publish_model_is_frozen() -> None:
    document = ModelConcordRowPublishOverlay(store_id="example")
    with pytest.raises(ValidationError):
        document.store_id = "other"
