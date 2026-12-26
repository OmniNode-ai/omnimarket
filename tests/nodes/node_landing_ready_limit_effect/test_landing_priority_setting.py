# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record landing_priority: its model carries no value and its keys are settable (OMN-27100)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.landing_priority import ModelLandingPriority
from tests.nodes.node_landing_ready_limit_effect.support import REPO, document
from tests.unit.nodes.node_overlay_setting_set.support import contract

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("field", sorted(ModelLandingPriority.model_fields))
def test_landing_priority_from_setting_has_no_default(field: str) -> None:
    record = document()
    del record[field]
    with pytest.raises(ValidationError, match=field):
        ModelLandingPriority.model_validate(record)


def _last_class_names_a_ticket(record: dict[str, Any]) -> None:
    record["classes"][-1]["tickets"] = ["OMN-3"]


def _middle_class_names_none(record: dict[str, Any]) -> None:
    record["classes"][1]["tickets"] = []


def _ticket_twice(record: dict[str, Any]) -> None:
    record["classes"][1]["tickets"] = ["OMN-1"]


def _name_twice(record: dict[str, Any]) -> None:
    record["classes"][1]["name"] = "unblocks"


def _no_room(record: dict[str, Any]) -> None:
    record["repositories"][REPO]["ready"] = 0


@pytest.mark.parametrize(
    "spoil",
    [
        _last_class_names_a_ticket,
        _middle_class_names_none,
        _ticket_twice,
        _name_twice,
        _no_room,
    ],
)
def test_an_ambiguous_record_is_refused(
    spoil: Callable[[dict[str, Any]], None],
) -> None:
    record = document()
    ModelLandingPriority.model_validate(record)
    spoil(record)
    with pytest.raises(ValidationError):
        ModelLandingPriority.model_validate(record)


def test_the_record_and_its_working_values_are_settable() -> None:
    rows = {
        r["key"]: r["document_model"]
        for r in contract()["settable_settings"]
        if r["overlay_id"] == "landing_priority"
    }
    assert set(rows) == {
        "document",
        "act",
        "classes",
        "repositories.{repository}.ready",
    }
    assert set(rows.values()) == {
        "omnimarket.models.landing_priority:ModelLandingPriority"
    }
