# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door keeps no overlay entry: queue bounds are contract defaults, claims and tenants come from the store.

Ruling 2026-12-11T22:33:08Z: the overlay entries are frozen, so a setting is a default in the node's own contract or is read
through the injected settings store. ``limits`` is the contract default; ``claims`` and ``tenants`` are store references.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml
from omnibase_core.types import JsonType

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_gateway_command_door_effect.asgi import (
    UnconfiguredApp,
    create_app,
)
from omnimarket.nodes.node_gateway_command_door_effect.overlay import (
    ModelCommandDoorDefaults,
    load_overlay,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_http_mount_overlay_check import (
    http_mount_overlay_id,
)
from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_gateway_command_door_effect"
)
EXAMPLE = yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text())


class _Store:
    def __init__(self, document: dict[str, JsonType] | None) -> None:
        self._document = document

    async def write_version(self, record: Mapping[str, JsonType]) -> bool:
        return False

    async def read_current(self, overlay_id: str) -> Mapping[str, JsonType] | None:
        if self._document is None:
            return None
        return {"overlay_id": overlay_id, "document": self._document}


def _store_document() -> dict[str, JsonType]:
    return {"claims": EXAMPLE["claims"], "tenants": EXAMPLE["tenants"]}


def test_the_node_requires_no_overlay_file() -> None:
    requirement = overlay_requirement(NODE_DIR)
    assert requirement is not None
    assert requirement.required is False
    assert requirement.uncovered_settings == ()


def test_limits_default_to_the_contract_and_the_store_supplies_the_rest() -> None:
    overlay = load_overlay({}, store=_Store(_store_document()))
    assert overlay.limits.model_dump(mode="json") == {
        **EXAMPLE["limits"],
        "allowed_kinds": list(EXAMPLE["limits"]["allowed_kinds"]),
    }
    assert len(overlay.tenants) == 1


def test_a_stored_limit_overrides_one_default_and_keeps_the_others() -> None:
    document: dict[str, JsonType] = {**_store_document(), "limits": {"max_wait_s": 5}}
    overlay = load_overlay({}, store=_Store(document))
    assert overlay.limits.max_wait_s == 5
    assert overlay.limits.lease_s == EXAMPLE["limits"]["lease_s"]


def test_a_store_with_no_claims_is_refused() -> None:
    with pytest.raises(NodeOverlayError):
        load_overlay({}, store=_Store({"tenants": EXAMPLE["tenants"]}))


def test_no_overlay_document_yields_the_contract_defaults() -> None:
    loaded = load_overlay({}, default=ModelCommandDoorDefaults.from_contract())
    assert isinstance(loaded, ModelCommandDoorDefaults)
    assert loaded.limits.max_wait_s == EXAMPLE["limits"]["max_wait_s"]
    assert loaded.limits.allowed_kinds == tuple(EXAMPLE["limits"]["allowed_kinds"])


def test_the_factory_without_any_document_answers_503_from_the_contract_defaults() -> (
    None
):
    app = create_app(environ={})
    assert isinstance(app, UnconfiguredApp)
    assert app.defaults == ModelCommandDoorDefaults.from_contract()


def test_the_http_mount_check_needs_no_overlay_file_for_the_node() -> None:
    repo_root = Path(__file__).resolve().parents[2].parent
    assert http_mount_overlay_id(repo_root, "node_gateway_command_door_effect") is None
