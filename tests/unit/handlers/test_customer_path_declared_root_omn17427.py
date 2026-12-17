# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A customer-path read in a process that declares no settings store reads the overlay root the process names (OMN-17427).

The cloud dev runtime declares no settings store; its settings source is the overlay secret mounted under the root its
own ``ONEX_SKILL_OVERLAY_ROOTS`` names (OMN-26964, ruling 2026-12-05T18:31:18Z). The customer-path reads of OMN-27465
ignored that root, so the inference effect refused every cloud delegation with "no call budget declared for task class
'summarization'" while the mounted file named 180 s for it (measured in the cloud dev effects pod, 2026-12-16).

A declared store still wins and is the only source when it is declared; no resolver root and no overlay clone is opened;
a process that names no root and no store still answers from its default or refuses.

Exemplar followed: test_customer_path_settings_store_omn27465.py (the fake store, the file root, the no-root guard).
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
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.routing.measured_correct_ceiling import CODE_BUDGET_OVERLAY_ID

pytestmark = pytest.mark.unit

FILE_DOCUMENT = (
    "class_budgets_s: {summarization: 180}\nsizing_margin: 1.5\nround_up_to_s: 10\n"
    "min_completed_samples: 3\nceiling_s: 600\ninput_ceilings: {backend-a: {summarization: 1}}\n"
)


class _EmptyStore:
    async def write_version(self, record: Any) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return None


@pytest.fixture
def no_store_declared(monkeypatch: pytest.MonkeyPatch) -> None:
    """The process declares no settings store, as the cloud dev runtime pods do (no ONEX_SETTINGS_STORE_KIND)."""
    from omnimarket.handlers.overlay_store import declared_source

    def _none(environ: Mapping[str, str], **kwargs: object) -> None:
        assert kwargs.get("bootstrap_overlay") is False
        return

    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", _none)


@pytest.fixture
def no_resolver_root(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test when a reader asks the resolver for roots or searches past the declared ones."""

    def _refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError(
            "a customer-path reader searched a root the process did not declare"
        )

    monkeypatch.setattr(node_overlay_reader, "find_node_overlay", _refuse)
    monkeypatch.setattr(node_overlay_reader, "resolved_overlay_roots", _refuse)
    monkeypatch.setattr(node_overlay_reader, "find_declared_overlay", _refuse)


def _mounted_root(tmp_path: Path, text: str = FILE_DOCUMENT) -> dict[str, str]:
    path = tmp_path / "mounted" / CODE_BUDGET_OVERLAY_ID / "overlay.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return {"HOME": str(tmp_path), "ONEX_SKILL_OVERLAY_ROOTS": str(path.parent.parent)}


def test_store_less_process_reads_its_declared_root(
    tmp_path: Path, no_store_declared: None, no_resolver_root: None
) -> None:
    env = _mounted_root(tmp_path)
    assert read_call_budget_s("summarization", env, files=False) == 180.0
    assert require_call_budget_s("summarization", env, files=False) == 180.0


def test_store_less_process_still_refuses_a_class_the_file_does_not_name(
    tmp_path: Path, no_store_declared: None, no_resolver_root: None
) -> None:
    env = _mounted_root(tmp_path)
    with pytest.raises(CallBudgetNotDeclaredError):
        require_call_budget_s("reasoning", env, files=False)


def test_declared_store_wins_over_the_root(
    tmp_path: Path, no_resolver_root: None
) -> None:
    env = _mounted_root(tmp_path)
    with pytest.raises(CallBudgetNotDeclaredError):
        require_call_budget_s("summarization", env, store=_EmptyStore(), files=False)


def test_no_root_and_no_store_opens_nothing(
    tmp_path: Path, no_store_declared: None, no_resolver_root: None
) -> None:
    env = {"HOME": str(tmp_path)}
    assert read_call_budget_s("summarization", env, files=False) is None
    with pytest.raises(CallBudgetNotDeclaredError):
        require_call_budget_s("summarization", env, files=False)


def test_a_broken_declared_file_refuses(
    tmp_path: Path, no_store_declared: None, no_resolver_root: None
) -> None:
    env = _mounted_root(tmp_path, text="class_budgets_s: [not, a, mapping\n")
    with pytest.raises(NodeOverlayError):
        read_call_budget_s("summarization", env, files=False)
