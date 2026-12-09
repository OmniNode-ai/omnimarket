# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The secret store node reads secret_store.references from the store-rendered overlay (OMN-20266)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.snapshot_root import render_document
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_secret_store_effect.models import (
    EnumSecretStoreOperation,
    EnumSecretStoreOutcome,
    ModelSecretStoreOverlay,
    ModelSecretStoreRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build
from tests.unit.nodes.node_secret_store_effect.test_overlay_references_and_local_provider import (
    _PROVIDER_REFERENCE,
    _REF,
    _resolve,
    _Store,
)

pytestmark = pytest.mark.unit

_ENV_PATH = "/shared/env/LAB_OPENROUTER_API_KEY"


def _overlay(**fields: object) -> ModelSecretStoreOverlay:
    return ModelSecretStoreOverlay.model_validate({"provider": "fake", **fields})


def _render(root: Path, document: Mapping[str, JsonValue]) -> None:
    target = root / "node_secret_store_effect" / "overlay.yaml"
    target.parent.mkdir(parents=True)
    target.write_bytes(render_document(document))


async def test_the_rendered_reference_resolves_the_alias(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": "node_secret_store_effect",
                "key": "secret_store.references",
                "value": {_REF: _ENV_PATH},
                "actor": ACTOR,
            }
        )
    )
    ((_, raw),) = bus.on(result.loaded_topic)
    _render(tmp_path, json.loads(raw)["document"])
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))

    store = _Store()
    reader = HandlerSecretStore(store=store, overlay=_overlay())
    assert await _resolve(reader) == (
        EnumSecretStoreOutcome.RESOLVED,
        "LAB_OPENROUTER_API_KEY",
    )
    assert store.reads == [_ENV_PATH]


async def test_the_rendered_reference_wins_over_the_machines_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _render(tmp_path, {"secret_store": {"references": {_REF: _ENV_PATH}}})
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    store = _Store()
    handler = HandlerSecretStore(
        store=store, overlay=_overlay(references={_REF: "/old/OTHER_KEY"})
    )
    await _resolve(handler)
    assert store.reads == [_ENV_PATH]


async def test_no_rendered_overlay_leaves_the_machines_config_reference(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    store = _Store()
    handler = HandlerSecretStore(
        store=store, overlay=_overlay(references={_REF: "/old/OTHER_KEY"})
    )
    await _resolve(handler)
    assert store.reads == ["/old/OTHER_KEY"]


async def test_a_malformed_rendered_overlay_is_misconfigured_and_reads_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _render(tmp_path, {"secret_store": {"references": {_REF: "not-a-path"}}})
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))
    store = _Store()
    handler = HandlerSecretStore(store=store, overlay=_overlay())
    result = await handler.handle(
        ModelSecretStoreRequest(
            operation=EnumSecretStoreOperation.RESOLVE,
            reference=_PROVIDER_REFERENCE,
        )
    )
    assert result.outcome is EnumSecretStoreOutcome.MISCONFIGURED
    assert store.reads == []
