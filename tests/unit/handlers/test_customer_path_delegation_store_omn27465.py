# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation-path handlers and nodes read their settings from the injected settings store (OMN-27465).

Each node resolves its settings document from the store it is given, its own contract default second, and opens no
overlay root or overlay clone. A machine with no clone and no root runs the same loaders.

Exemplar followed: test_customer_path_nodes_store_omn27465.py (the fake store and the poisoned root).
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import node_overlay_reader
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError

pytestmark = pytest.mark.unit

SRC = Path(node_overlay_reader.__file__).resolve().parents[1]

#: The customer-path delegation modules moved off the overlay reader; none may name an overlay root or its resolver again.
MOVED_MODULES = (
    "handlers/delegation_eval_read_binding.py",
    "nodes/node_floor_delegation_history_effect/handlers/handler_floor_delegation_history.py",
    "nodes/node_delegation_receipt_verdict_compute/handlers/handler_receipt_verdict.py",
    "nodes/node_delegation_check_probe_effect/handlers/adapter_gateway.py",
    "nodes/node_delegation_completion_rate_effect/overlay.py",
    "nodes/node_delegation_second_arm_scheduled_effect/handlers/handler_second_arm_scheduled.py",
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

    monkeypatch.setattr(node_overlay_reader, "find_node_overlay", _refuse)
    monkeypatch.setattr(node_overlay_reader, "resolved_overlay_roots", _refuse)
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


def test_customer_path_reads_store_not_clone_build_tenant_row_query_from_store(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.handlers.delegation_eval_read_binding import build_tenant_row_query

    store = _FakeStore({"delegation_eval_sources": {"read_dsn_env": "X_DSN"}})
    environ: dict[str, str] = {"X_DSN": "postgresql://u@h/d"}
    query = build_tenant_row_query("t1", environ, store=store)
    assert query is not None
    assert store.reads == ["delegation_eval_sources"]
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_empty_store_refuses_by_name(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.handlers.delegation_eval_read_binding import (
        MISSING_KEY,
        build_tenant_row_query,
    )
    from omnimarket.handlers.node_overlay_reader import NodeOverlayError

    with pytest.raises(NodeOverlayError, match=MISSING_KEY):
        build_tenant_row_query("t1", {}, store=_FakeStore({}))
    assert no_root_opened() == []


def test_customer_path_reads_store_not_clone_completion_rate_overlay_takes_store_no_file(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_delegation_completion_rate_effect import overlay

    params_overlay = inspect.signature(overlay.load_overlay).parameters
    assert "store" in params_overlay
    assert "file" not in params_overlay

    params_rate = inspect.signature(overlay.load_rate_overlay).parameters
    assert "store" in params_rate
    assert "file" not in params_rate
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_completion_rate_empty_store_raises(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_delegation_completion_rate_effect import overlay

    with pytest.raises(
        NodeOverlayNotFoundError, match="node_delegation_completion_rate"
    ):
        overlay.load_overlay({}, store=_FakeStore({}))
    assert no_root_opened() == []


def test_customer_path_reads_store_not_clone_check_probe_gateway_takes_store_no_file_env(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_delegation_check_probe_effect.handlers import (
        adapter_gateway,
    )

    params = inspect.signature(adapter_gateway.load_gateway_row).parameters
    assert "store" in params
    assert "file_env" not in params
    assert no_root_opened() == []


def test_customer_path_runs_without_overlays_clone_check_probe_empty_store_raises(
    no_root_opened: Callable[[], list[str]],
) -> None:
    from omnimarket.nodes.node_delegation_check_probe_effect.handlers import (
        adapter_gateway,
    )

    with pytest.raises(NodeOverlayNotFoundError):
        adapter_gateway.load_gateway_row(store=_FakeStore({}))
    assert no_root_opened() == []


def test_customer_path_reads_store_not_clone_floor_history_takes_a_store() -> None:
    from omnimarket.nodes.node_floor_delegation_history_effect.handlers.handler_floor_delegation_history import (
        load_runtime,
    )

    assert "store" in inspect.signature(load_runtime).parameters


def test_customer_path_runs_without_overlays_clone_receipt_verdict_reads_store_only(
    no_root_opened: Callable[[], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from omnimarket.handlers.overlay_store import customer_path_settings
    from omnimarket.nodes.node_delegation_receipt_verdict_compute.handlers.handler_receipt_verdict import (
        HandlerReceiptVerdict,
    )

    store = _FakeStore({})
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda _overlay_id, _environ: store,
    )
    HandlerReceiptVerdict()
    assert store.reads == ["node_delegation_receipt_verdict_compute"]
    assert no_root_opened() == []
