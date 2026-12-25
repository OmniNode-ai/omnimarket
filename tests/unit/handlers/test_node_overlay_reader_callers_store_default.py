# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A real caller of the structured overlay loader gets the declared store first by default (OMN-27410).

The loader's own tests pass a throwaway model; this file runs a caller that passes no store, the delegation step order
overlay reader, the way a process wires it: the store is declared by ``ONEX_SETTINGS_STORE_KIND`` and built by the real
declared source, and only the registered backends are replaced.

Exemplar followed: test_node_overlay_reader_store_default.py (the fake store and the file root).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.delegation_step_order_overlay import (
    load_delegation_step_order_overlay,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_store import store_wiring
from omnimarket.models.model_delegation_step_order_overlay import (
    DELEGATION_STEP_ORDER_OVERLAY_ID,
)
from omnimarket.models.overlay_store.model_store_backend import ModelStoreBackendSpec

pytestmark = pytest.mark.unit

KIND = "store_fake"
FROM_STORE = {
    "code_engine_order": ["glm"],
    "engine_programs": {"lab": None, "glm": "claude"},
}
FROM_FILE = "code_engine_order: [lab]\nengine_programs:\n  lab: null\n  glm: claude\n"


class _FakeStore:
    def __init__(self) -> None:
        self.record: dict[str, Any] | None = None
        self.fail: Exception | None = None
        self.reads: list[str] = []

    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        self.reads.append(overlay_id)
        if self.fail is not None:
            raise self.fail
        return self.record


class _FakeBackend:
    spec = ModelStoreBackendSpec(kind=KIND)

    def __init__(self, store: _FakeStore) -> None:
        self.store = store

    def build(self, inputs: Mapping[str, str], secrets: Mapping[str, str]) -> Any:
        return self.store


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> _FakeStore:
    fake = _FakeStore()
    backend = _FakeBackend(fake)
    monkeypatch.setattr(
        store_wiring, "load_registered_backends", lambda: {KIND: backend}
    )
    return fake


def _env(root: Path) -> dict[str, str]:
    path = root / DELEGATION_STEP_ORDER_OVERLAY_ID / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(FROM_FILE, encoding="utf-8")
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(root), "ONEX_SETTINGS_STORE_KIND": KIND}


def test_a_caller_with_no_store_argument_gets_the_declared_store_record(
    tmp_path: Path, store: _FakeStore
) -> None:
    store.record = {"document": FROM_STORE}
    loaded = load_delegation_step_order_overlay(_env(tmp_path))
    assert loaded is not None
    assert loaded.code_engine_order == ("glm",)
    assert store.reads == [DELEGATION_STEP_ORDER_OVERLAY_ID]


def test_a_caller_with_no_store_argument_answers_none_and_reads_no_file_when_the_store_holds_no_record(
    tmp_path: Path, store: _FakeStore
) -> None:
    # OMN-27465: the step order is on the customer path; the file under the declared root is no longer read.
    assert load_delegation_step_order_overlay(_env(tmp_path)) is None
    assert store.reads == [DELEGATION_STEP_ORDER_OVERLAY_ID]


def test_a_caller_with_no_store_argument_is_refused_when_the_declared_store_is_down(
    tmp_path: Path, store: _FakeStore
) -> None:
    store.fail = ConnectionError("down")
    with pytest.raises(NodeOverlayError, match=DELEGATION_STEP_ORDER_OVERLAY_ID):
        load_delegation_step_order_overlay(_env(tmp_path))
