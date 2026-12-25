# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Codex model choice: no model by default, a declared id when asked, a refusal otherwise."""

from __future__ import annotations

import importlib
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.nodes.node_codex_model_compute.handlers import handler_codex_model as h
from omnimarket.nodes.node_codex_model_compute.models.model_codex_model import (
    ModelCodexModelRequest,
    ModelCodexModelResult,
)
from tests.node_overlay_support import install_node_overlay

DECLARED = ("gpt-6.2-sol", "gpt-6.2-astra")


@pytest.fixture(autouse=True)
def declared_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_node_overlay(
        monkeypatch,
        tmp_path / "declared",
        "node_codex_model_compute",
        {"codex_models": list(DECLARED)},
    )


def _resolve(**facts: object) -> ModelCodexModelResult:
    return h.HandlerCodexModel().handle(ModelCodexModelRequest(**facts))


def test_no_model_asked_returns_no_model_the_account_default() -> None:
    result = _resolve()
    assert result.accepted is True
    assert result.model is None
    assert result.declared == DECLARED


@pytest.mark.parametrize("blank", ["", "  "])
def test_blank_model_is_the_account_default(blank: str) -> None:
    result = _resolve(codex_model=blank)
    assert result.accepted is True
    assert result.model is None


@pytest.mark.parametrize("declared", DECLARED)
def test_declared_id_is_returned(declared: str) -> None:
    result = _resolve(codex_model=declared)
    assert (result.accepted, result.model) == (True, declared)


@pytest.mark.parametrize(
    "undeclared", ["gpt-5.6-sol", "GPT-6.2-SOL", "gpt-6.2-sol ", "gpt-6.2", "sonnet"]
)
def test_undeclared_id_is_refused_with_the_declared_ids_named(undeclared: str) -> None:
    result = _resolve(codex_model=undeclared)
    assert result.accepted is False
    assert result.model is None
    assert all(model in result.reason for model in DECLARED)
    assert (
        repr(undeclared.strip()) in result.reason or undeclared.strip() in result.reason
    )


def test_overlay_replaces_the_declared_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_node_overlay(
        monkeypatch, tmp_path, "node_codex_model_compute", {"codex_models": ["gpt-x"]}
    )
    handler = h.HandlerCodexModel()
    assert handler.handle(ModelCodexModelRequest(codex_model="gpt-x")).model == "gpt-x"
    refused = handler.handle(ModelCodexModelRequest(codex_model="gpt-6.2-sol"))
    assert refused.accepted is False
    assert refused.declared == ("gpt-x",)


def test_no_overlay_refuses_instead_of_guessing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "empty"))
    with pytest.raises(NodeOverlayNotFoundError):
        h.HandlerCodexModel()


def test_broken_overlay_refuses_instead_of_falling_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_node_overlay(
        monkeypatch, tmp_path, "node_codex_model_compute", {"codex_models": []}
    )
    with pytest.raises(NodeOverlayError):
        h.HandlerCodexModel()


def test_request_rejects_undeclared_fields() -> None:
    with pytest.raises(ValidationError):
        ModelCodexModelRequest.model_validate({"model": "gpt-6.2-sol"})


def test_contract_binding_and_installed_entry_point() -> None:
    contract = yaml.safe_load(h.CONTRACT_PATH.read_text())
    binding = contract["handler"]
    cls = getattr(importlib.import_module(binding["module"]), binding["class"])
    assert "codex_models" in contract["overlay"]
    assert not any(m in h.CONTRACT_PATH.read_text() for m in DECLARED)
    request = ModelCodexModelRequest(codex_model="gpt-6.2-astra")
    result = cls().handle(request)
    entry = next(
        e for e in entry_points(group="onex.nodes") if e.name == contract["name"]
    )
    node = entry.load().NodeCodexModelCompute
    assert node().handle(request) == result
    metadata = yaml.safe_load((h.CONTRACT_PATH.parent / "metadata.yaml").read_text())
    assert metadata["name"] == contract["name"]


SELECTING = {
    "codex_models": list(DECLARED),
    "initial_model": "gpt-6.2-sol",
    "escalation_model": "gpt-6.2-astra",
    "escalation_round_threshold": 2,
}


@pytest.fixture
def selecting_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_node_overlay(
        monkeypatch, tmp_path / "sel", "node_codex_model_compute", SELECTING
    )


@pytest.mark.parametrize(
    ("brief", "expected"),
    [
        ("Report. Read-only.\n", "gpt-6.2-sol"),
        ("Report.\nSecurity scope: yes\n", "gpt-6.2-astra"),
        ("Report.\nSecurity scope: no\n", "gpt-6.2-sol"),
        ("Report.\nRound: 1\n", "gpt-6.2-sol"),
        ("Report.\nRound: 2\n", "gpt-6.2-astra"),
    ],
)
def test_overlay_with_selection_keys_loads_and_chooses_by_brief(
    selecting_overlay: None, brief: str, expected: str
) -> None:
    """The deployed overlay carries the selection keys and the runner sends the brief (OMN-19998)."""
    result = _resolve(brief=brief)
    assert (result.accepted, result.model) == (True, expected)


def test_selected_id_must_be_declared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_node_overlay(
        monkeypatch,
        tmp_path,
        "node_codex_model_compute",
        {**SELECTING, "initial_model": "gpt-z"},
    )
    with pytest.raises(NodeOverlayError):
        h.HandlerCodexModel()


def test_an_asked_declared_id_wins_over_the_brief(selecting_overlay: None) -> None:
    result = _resolve(codex_model="gpt-6.2-sol", brief="Security scope: yes\n")
    assert result.model == "gpt-6.2-sol"


@pytest.mark.parametrize(
    ("facts", "expected"),
    [
        ({}, "gpt-6.2-sol"),
        ({"security_scope": True}, "gpt-6.2-astra"),
        ({"security_scope": False, "round_count": 1}, "gpt-6.2-sol"),
        ({"round_count": 2}, "gpt-6.2-astra"),
        ({"round_count": 3}, "gpt-6.2-astra"),
        # a typed fact wins over the brief text, and the brief still fills an omitted one
        ({"security_scope": False, "brief": "Security scope: yes\n"}, "gpt-6.2-sol"),
        ({"round_count": 1, "brief": "Round: 5\n"}, "gpt-6.2-sol"),
    ],
)
def test_typed_scope_and_round_choose_the_overlay_model(
    selecting_overlay: None, facts: dict[str, object], expected: str
) -> None:
    result = _resolve(**facts)
    assert (result.accepted, result.model) == (True, expected)


def test_asked_declared_id_wins_over_typed_facts(selecting_overlay: None) -> None:
    result = _resolve(codex_model="gpt-6.2-sol", security_scope=True, round_count=9)
    assert result.model == "gpt-6.2-sol"


def test_undeclared_id_is_refused_whatever_the_typed_facts(
    selecting_overlay: None,
) -> None:
    result = _resolve(codex_model="gpt-9", security_scope=True)
    assert (result.accepted, result.model) == (False, None)


@pytest.mark.parametrize(
    "bad", [{"round_count": 0}, {"round_count": "2"}, {"security_scope": "yes"}]
)
def test_typed_facts_are_strict(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ModelCodexModelRequest(**bad)
