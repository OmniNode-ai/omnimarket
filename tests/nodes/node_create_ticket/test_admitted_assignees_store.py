# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The admitted-assignee set reads the environment first, then the settings store (OMN-27663)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.ticket_write_admission import admitted_assignees

_ENV = "ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"


class _Store:
    """An injected settings store: one record per overlay id, or none."""

    def __init__(self, document: dict[str, object] | None) -> None:
        self._document = document
        self.asked: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.asked.append(overlay_id)
        if self._document is None:
            return None
        return {"document": self._document, "revision": 1}


def test_store_record_admits_the_named_assignee() -> None:
    store = _Store({"admitted_assignees": ["Operator-Name", "other"]})
    assert admitted_assignees({}, store=store) == frozenset({"operator-name", "other"})
    assert store.asked == ["node_ticket_write_admission"]


def test_environment_wins_over_the_store() -> None:
    store = _Store({"admitted_assignees": ["from-store"]})
    assert admitted_assignees({_ENV: "From-Env"}, store=store) == frozenset(
        {"from-env"}
    )
    assert store.asked == []


def test_no_record_gives_the_empty_set() -> None:
    assert admitted_assignees({}, store=_Store(None)) == frozenset()


def test_no_declared_store_gives_the_empty_set() -> None:
    assert admitted_assignees({}) == frozenset()


def test_an_empty_stored_list_is_valid_and_admits_no_one() -> None:
    store = _Store({"admitted_assignees": []})
    assert admitted_assignees({}, store=store) == frozenset()


def test_a_store_that_does_not_answer_is_refused() -> None:
    class Broken:
        async def read_current(self, overlay_id: str) -> None:
            raise ConnectionError(overlay_id)

    with pytest.raises(NodeOverlayError):
        admitted_assignees({}, store=Broken())


def test_the_setting_is_declared_settable_and_its_model_validates_a_list() -> None:
    import yaml

    from omnimarket.models.overlay_documents.model_ticket_write_admission_overlay import (
        ModelTicketWriteAdmissionOverlay,
    )

    contract = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
    )
    rows = yaml.safe_load(contract.read_text())["settable_settings"]
    (row,) = [r for r in rows if r["overlay_id"] == "node_ticket_write_admission"]
    assert (row["key"], row["loader_asserted"], row["first_document"]) == (
        "admitted_assignees",
        False,
        {},
    )
    assert row["whole_document"] is True
    assert row["document_model"].endswith(":ModelTicketWriteAdmissionOverlay")
    assert ModelTicketWriteAdmissionOverlay.model_validate(
        {"admitted_assignees": ["a"]}
    ).admitted_assignees == ("a",)
    assert (
        ModelTicketWriteAdmissionOverlay.model_validate(
            {"admitted_assignees": []}
        ).admitted_assignees
        == ()
    )
    with pytest.raises(ValidationError):
        ModelTicketWriteAdmissionOverlay.model_validate({"admitted_assignees": "a"})
