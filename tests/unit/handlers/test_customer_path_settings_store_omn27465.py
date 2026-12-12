# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer-path delegation readers take their settings from the injected settings store (OMN-27465).

A reader on the customer path resolves its setting from the store it is given and its own contract default second, and
never opens an overlay root or the overlay clone. A machine with no overlay clone and no overlay root runs the same
readers from the store and the contract defaults.

Exemplar followed: test_node_overlay_reader_callers_store_default.py (the fake store and the file root).
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers import node_overlay_reader
from omnimarket.handlers.delegation_call_budget_reader import (
    CallBudgetNotDeclaredError,
    read_call_budget_s,
    require_call_budget_s,
    require_call_ceiling_s,
)
from omnimarket.handlers.delegation_sampling_reader import read_sampling_settings
from omnimarket.handlers.delegation_step_order_overlay import (
    load_delegation_step_order_overlay,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store as _real_resolve,
)
from omnimarket.handlers.routing.measured_correct_ceiling import (
    CODE_BUDGET_OVERLAY_ID,
    measured_correct_ceiling,
)
from omnimarket.models.model_delegation_step_order_overlay import (
    DELEGATION_STEP_ORDER_OVERLAY_ID,
)

pytestmark = pytest.mark.unit

BUDGET_DOCUMENT: dict[str, Any] = {
    "class_budgets_s": {"reasoning": 123.0},
    "sizing_margin": 1.5,
    "round_up_to_s": 10.0,
    "min_completed_samples": 3,
    "ceiling_s": 456.0,
    "input_ceilings": {"backend-a": {"reasoning": 4321}},
}
FILE_DOCUMENT = (
    "class_budgets_s: {reasoning: 999}\nsizing_margin: 1.5\nround_up_to_s: 10\n"
    "min_completed_samples: 3\nceiling_s: 888\ninput_ceilings: {backend-a: {reasoning: 1}}\n"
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
def no_root_opened(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Fail the test when a reader searches an overlay root or opens the overlay clone."""
    opened: list[str] = []

    def _refuse(*args: object, **kwargs: object) -> None:
        opened.append("overlay root search")
        raise AssertionError("a customer-path reader opened an overlay root")

    monkeypatch.setattr(node_overlay_reader, "find_node_overlay", _refuse)
    monkeypatch.setattr(node_overlay_reader, "resolved_overlay_roots", _refuse)
    monkeypatch.setattr(node_overlay_reader, "find_declared_overlay", _refuse)
    return opened


def _root_with_file(tmp_path: Path) -> dict[str, str]:
    path = tmp_path / CODE_BUDGET_OVERLAY_ID / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(FILE_DOCUMENT, encoding="utf-8")
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}


def test_customer_path_reads_store_not_clone(
    tmp_path: Path, no_root_opened: list[str]
) -> None:
    store = _FakeStore({CODE_BUDGET_OVERLAY_ID: BUDGET_DOCUMENT})
    env = _root_with_file(tmp_path)
    assert read_call_budget_s("reasoning", env, store=store, files=False) == 123.0
    assert require_call_budget_s("reasoning", env, store=store, files=False) == 123.0
    assert require_call_ceiling_s(env, store=store, files=False) == 456.0
    assert (
        measured_correct_ceiling(
            "backend-a", "reasoning", env, store=store, files=False
        )
        == 4321
    )
    assert read_sampling_settings("reasoning", env, store=store, files=False) is None
    assert store.reads
    assert set(store.reads) == {CODE_BUDGET_OVERLAY_ID}
    assert no_root_opened == []


def test_customer_path_reads_store_not_clone_for_the_step_order(
    tmp_path: Path, no_root_opened: list[str]
) -> None:
    document = {
        "code_engine_order": ["glm"],
        "engine_programs": {"lab": None, "glm": "claude"},
    }
    store = _FakeStore({DELEGATION_STEP_ORDER_OVERLAY_ID: document})
    loaded = load_delegation_step_order_overlay(
        _root_with_file(tmp_path), store=store, files=False
    )
    assert loaded is not None
    assert loaded.code_engine_order == ("glm",)
    assert no_root_opened == []


def test_customer_path_runs_without_overlays_clone(
    tmp_path: Path, no_root_opened: list[str]
) -> None:
    """No overlay clone, no overlay root and an empty store: every reader answers from its contract default."""
    env = {"HOME": str(tmp_path), "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path / "absent")}
    empty = _FakeStore({})
    assert read_call_budget_s("reasoning", env, store=empty, files=False) is None
    assert read_sampling_settings("reasoning", env, store=empty, files=False) is None
    assert (
        measured_correct_ceiling(
            "backend-a", "reasoning", env, store=empty, files=False
        )
        is None
    )
    assert load_delegation_step_order_overlay(env, store=empty, files=False) is None
    with pytest.raises(CallBudgetNotDeclaredError):
        require_call_budget_s("reasoning", env, store=empty, files=False)
    assert no_root_opened == []


def test_customer_path_runs_without_overlays_clone_and_without_a_store(
    tmp_path: Path, no_root_opened: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A process that declares no store at all (no kind, no bootstrap file) reads no root either."""
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)

    def _declares_no_store(environ: Mapping[str, str], **kwargs: object) -> None:
        assert environ is not None
        assert kwargs.get("bootstrap_overlay") is False

    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.declared_source.resolve_declared_overlay_store",
        _declares_no_store,
    )
    env = {"HOME": str(tmp_path), "OMNI_HOME": str(tmp_path / "no-registry")}
    assert read_call_budget_s("reasoning", env, files=False) is None
    assert load_delegation_step_order_overlay(env, files=False) is None
    assert no_root_opened == []


def test_customer_path_declared_source_opens_no_overlay_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The declared source, asked for the customer path, names its store from the process inputs and searches no root."""
    from omnimarket.handlers.overlay_store import declared_source

    def _refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the declared source searched an overlay root")

    monkeypatch.setattr(declared_source, "find_node_overlay", _refuse)
    # The suite's fixture replaces the module attribute; the real one, bound at import, is what this test runs.
    resolve = _real_resolve
    assert resolve({"HOME": str(tmp_path)}, bootstrap_overlay=False) is None
    with pytest.raises(AssertionError, match="searched an overlay root"):
        resolve({"HOME": str(tmp_path)})
