# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's settings come from the settings store, with the contract's own defaults to start from (OMN-24015).

No settings file exists for the node. An empty store starts the node from the contract defaults; a stored value
replaces the default; a stray stored key or a store that cannot answer is refused, never guessed.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.models.model_topic_required_absent import ModelRequiredAbsentRule
from omnimarket.nodes.node_overlay_store_read_effect.handlers.handler_overlay_store_read import (
    OverlayStaleError,
)
from omnimarket.nodes.node_topic_required_absent_compute import (
    overlay as overlay_module,
)
from omnimarket.nodes.node_topic_required_absent_compute.overlay import (
    NODE_NAME,
    contract_defaults,
    load_required_absent_rule,
)

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_topic_required_absent_compute"
)
SET_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)


def test_an_empty_store_starts_the_node_from_its_contract_defaults() -> None:
    asked: list[str] = []

    def empty_store(overlay_id: str) -> dict[str, object] | None:
        asked.append(overlay_id)
        return None

    rule = load_required_absent_rule(reader=empty_store)
    assert asked == [NODE_NAME]
    assert rule == ModelRequiredAbsentRule(**contract_defaults())
    assert rule.min_live_topics == 10


def test_a_stored_value_replaces_the_contract_default() -> None:
    rule = load_required_absent_rule(reader=lambda _id: {"min_live_topics": 3})
    assert rule.min_live_topics == 3


def test_a_stored_stray_key_is_refused() -> None:
    with pytest.raises(NodeOverlayError):
        load_required_absent_rule(reader=lambda _id: {"min_live_topics": 3, "extra": 1})


def test_a_reader_that_raises_is_refused_not_defaulted() -> None:
    def stale(_id: str) -> dict[str, object] | None:
        raise NodeOverlayError("the store snapshot is stale")

    with pytest.raises(NodeOverlayError):
        load_required_absent_rule(reader=stale)


def test_a_host_whose_store_keeps_no_row_of_the_overlay_starts_from_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def not_kept(overlay_id: str, environ: object = None) -> object:
        raise NodeOverlayError(f"overlay {overlay_id}: this host keeps ['lab_hosts']")

    monkeypatch.setattr(overlay_module, "read_overlay", not_kept)
    assert load_required_absent_rule().min_live_topics == 10


def test_a_stale_store_row_is_refused_not_defaulted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def stale(overlay_id: str, environ: object = None) -> object:
        raise OverlayStaleError(f"overlay {overlay_id}: stale")

    monkeypatch.setattr(overlay_module, "read_overlay", stale)
    with pytest.raises(OverlayStaleError):
        load_required_absent_rule()


def test_no_settings_file_is_shipped_with_the_node() -> None:
    assert sorted(p.name for p in NODE_DIR.glob("overlay*.yaml")) == []


def test_the_setting_is_declared_settable_through_the_set_node() -> None:
    rows = yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
    (row,) = [r for r in rows if r["overlay_id"] == NODE_NAME]
    assert row["key"] == "min_live_topics"
    # The first record the store holds is the contract defaults, so a first set validates through the model.
    ModelRequiredAbsentRule.model_validate(row["first_document"])
    assert row["first_document"] == contract_defaults()


def test_control_a_stray_key_is_refused_by_the_model() -> None:
    with pytest.raises(ValidationError):
        ModelRequiredAbsentRule.model_validate({"min_live_topics": 10, "extra": 1})


def test_control_a_missing_minimum_is_refused_by_the_model() -> None:
    with pytest.raises(ValidationError):
        ModelRequiredAbsentRule.model_validate({})
