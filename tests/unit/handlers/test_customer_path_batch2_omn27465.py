# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The second customer-path batch reads its settings from the injected settings store (OMN-27465).

The delegation step order, the delegation eval read binding, the runtime bus forward node, the build delegation checks
node and the sign-in settings resolve a setting from the store they are given, then their own contract default, and
open no overlay root or overlay clone.

Exemplar followed: test_customer_path_nodes_store_omn27465.py (the fake store, the poisoned root, the name scan).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import node_overlay_reader
from omnimarket.models.model_delegation_step_order_overlay import (
    DELEGATION_STEP_ORDER_OVERLAY_ID,
)

pytestmark = pytest.mark.unit

SRC = Path(node_overlay_reader.__file__).resolve().parents[1]

MOVED_MODULES = (
    "handlers/delegation_step_order_overlay.py",
    "handlers/delegation_step_order.py",
    "handlers/delegation_eval_read_binding.py",
    "nodes/node_runtime_bus_forward_effect/overlay.py",
    "nodes/node_runtime_bus_forward_effect/adapter_core_forwarder.py",
    "nodes/node_build_delegation_checks/overlay.py",
    "nodes/node_onex_sign_in_effect/handlers/sign_in_settings.py",
)
FORBIDDEN = (
    "OVERLA" + "YS_CLONE",
    "ONEX_SKILL_OVERLAY" + "_ROOTS",
    "overlay" + "_roots",
    "node_overlay" + "_reader",
    "overlay" + "_keys",
)


class _FakeStore:
    def __init__(self, documents: Mapping[str, Any]) -> None:
        self.documents = dict(documents)
        self.reads: list[str] = []

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        document = self.documents.get(overlay_id)
        return None if document is None else {"document": document}


@pytest.fixture
def no_root_opened(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[[], list[str]]:
    """Fail the test when anything searches an overlay root; a poisoned root and clone sit in the environment."""
    opened: list[str] = []

    def _refuse(*args: object, **kwargs: object) -> None:
        opened.append("overlay root search")
        raise AssertionError("a customer-path node opened an overlay root")

    for name in (
        "find_node_overlay",
        "resolved_overlay_roots",
        "find_declared_overlay",
    ):
        monkeypatch.setattr(node_overlay_reader, name, _refuse)
    poisoned = tmp_path / "clone"
    poisoned.mkdir()
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(poisoned))
    monkeypatch.setenv("OVERLAYS_CLONE", str(poisoned))
    return lambda: opened


@pytest.mark.parametrize("relative", MOVED_MODULES)
def test_customer_path_reads_store_not_clone_module_names_no_root(
    relative: str,
) -> None:
    text = (SRC / relative).read_text(encoding="utf-8")
    assert [name for name in FORBIDDEN if name in text] == []


def test_customer_path_reads_store_not_clone_step_order_from_store(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.handlers.delegation_step_order_overlay import (
        load_delegation_step_order_overlay,
    )

    assert (
        "files" not in inspect.signature(load_delegation_step_order_overlay).parameters
    )
    document = {
        "code_engine_order": ["glm"],
        "engine_programs": {"lab": None, "glm": "claude"},
    }
    store = _FakeStore({DELEGATION_STEP_ORDER_OVERLAY_ID: document})
    loaded = load_delegation_step_order_overlay({}, store=store)
    assert loaded is not None
    assert loaded.code_engine_order == ("glm",)
    assert store.reads == [DELEGATION_STEP_ORDER_OVERLAY_ID]
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_step_order_empty_store_is_none(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.handlers.delegation_step_order_overlay import (
        load_delegation_step_order_overlay,
    )

    assert load_delegation_step_order_overlay({}, store=_FakeStore({})) is None
    assert no_root_opened() == []


def test_customer_path_reads_store_not_clone_build_checks_from_store(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_build_delegation_checks.overlay import (
        NODE_NAME,
        load_overlay,
    )

    store = _FakeStore({NODE_NAME: {"checks": ["C11"]}})
    assert load_overlay({}, store=store).checks == ("C11",)
    assert store.reads == [NODE_NAME]
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_build_checks_default(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.models.overlay_documents.model_build_delegation_checks_overlay import (
        DELEGATION_CHECKS,
        ModelBuildDelegationChecksOverlay,
    )
    from omnimarket.nodes.node_build_delegation_checks.overlay import load_overlay

    loaded = load_overlay({}, store=_FakeStore({}))
    assert loaded == ModelBuildDelegationChecksOverlay()
    assert loaded.checks == DELEGATION_CHECKS
    assert no_root_opened() == []


def test_customer_path_reads_store_not_clone_bus_forward_from_store(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.handlers.overlay_store.overlay_errors import (
        NodeOverlayNotFoundError,
    )
    from omnimarket.nodes.node_runtime_bus_forward_effect.overlay import (
        NODE_NAME,
        load_overlay,
    )

    document = {
        "event_bus": {"type": "kafka", "lane": "dev"},
        "max_events": 10,
        "flush_timeout_seconds": 5.0,
        "allowed_topic_prefixes": ["onex.evt."],
    }
    store = _FakeStore({NODE_NAME: document})
    assert load_overlay({}, store=store).max_events == 10
    assert store.reads == [NODE_NAME]
    with pytest.raises(NodeOverlayNotFoundError):
        load_overlay({}, store=_FakeStore({}))
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_sign_in_default(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers import sign_in_settings

    declared = sign_in_settings.read_sign_in_settings().account_optional_for_local_use
    assert sign_in_settings.account_optional_for_local_use() is declared
    assert no_root_opened() == []
