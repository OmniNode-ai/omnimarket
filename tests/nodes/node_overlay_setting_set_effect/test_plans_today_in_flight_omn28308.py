# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store accepts the plans-today in-flight number and refuses anything else (OMN-28308)."""

from __future__ import annotations

import importlib
from importlib import resources

import pytest
import yaml
from pydantic import BaseModel, ValidationError

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_settable_setting import (
    ModelSettableSetting,
)

pytestmark = pytest.mark.unit


def _setting() -> ModelSettableSetting:
    text = (
        resources.files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    found = [
        setting
        for setting in load_settable_settings(yaml.safe_load(text))
        if setting.overlay_id == "plans_today"
    ]
    assert len(found) == 1, "plans_today must be declared settable exactly once"
    return found[0]


def _model() -> type[BaseModel]:
    module, _, name = _setting().document_model.partition(":")
    model: type[BaseModel] = getattr(importlib.import_module(module), name)
    return model


def test_the_key_resolves_and_no_number_is_shipped() -> None:
    setting = _setting()
    assert setting.resolve("summary_in_flight") == "summary_in_flight"
    assert setting.first_document == {}
    assert _model().model_validate({}).model_dump()["summary_in_flight"] is None


def test_an_integer_of_at_least_one_is_accepted() -> None:
    document = _model().model_validate({"summary_in_flight": 4})
    assert document.model_dump()["summary_in_flight"] == 4


@pytest.mark.parametrize(
    "document",
    [
        {"summary_in_flight": 0},
        {"summary_in_flight": "4"},
        {"summary_in_flight": True},
        {"summary_in_flight": 4, "other": 1},
    ],
)
def test_anything_else_is_refused(document: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _model().model_validate(document)
