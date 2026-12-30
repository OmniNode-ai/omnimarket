# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of the delegation step order: its model and its loader (OMN-24507).

The overlay is present but invalid, never a default: a document that names an engine twice, leaves an engine without a
program or carries an engine word or key outside the model refuses, and the loader's store reader refuses the same way
with :class:`~omnimarket.handlers.overlay_store.overlay_errors.NodeOverlayError`.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.handlers.delegation_step_order_overlay import (
    load_delegation_step_order_overlay,
)
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.models.model_delegation_step_order_overlay import (
    ModelDelegationStepOrderOverlay,
)

pytestmark = pytest.mark.unit


def _golden() -> dict[str, object]:
    return {
        "code_engine_order": ["lab", "glm"],
        "engine_programs": {"lab": None, "glm": "claude"},
    }


class _Store:
    """The injected settings store: one document, or no record."""

    def __init__(self, document: object | None) -> None:
        self.document = document

    async def write_version(self, record: object) -> bool:
        raise AssertionError("a reader never writes the store")

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        return None if self.document is None else {"document": self.document}


def test_a_golden_overlay_validates() -> None:
    overlay = ModelDelegationStepOrderOverlay.model_validate(_golden())
    assert overlay.code_engine_order == ("lab", "glm")
    assert overlay.engine_programs == {"lab": None, "glm": "claude"}


def test_an_order_that_names_an_engine_twice_is_refused() -> None:
    document = _golden()
    document["code_engine_order"] = ["lab", "glm", "lab"]
    with pytest.raises(ValidationError):
        ModelDelegationStepOrderOverlay.model_validate(document)


def test_engine_programs_missing_an_engine_is_refused() -> None:
    document = _golden()
    document["engine_programs"] = {"lab": None}
    with pytest.raises(ValidationError):
        ModelDelegationStepOrderOverlay.model_validate(document)


@pytest.mark.parametrize("where", ["code_engine_order", "engine_programs"])
def test_an_unknown_engine_word_is_refused(where: str) -> None:
    document = _golden()
    if where == "code_engine_order":
        document["code_engine_order"] = ["lab", "codex"]
    else:
        document["engine_programs"] = {"lab": None, "glm": None, "codex": "claude"}
    with pytest.raises(ValidationError):
        ModelDelegationStepOrderOverlay.model_validate(document)


def test_an_extra_key_is_refused() -> None:
    document = _golden()
    document["stray"] = 1
    with pytest.raises(ValidationError):
        ModelDelegationStepOrderOverlay.model_validate(document)


def test_the_loader_answers_none_when_the_store_holds_no_record() -> None:
    assert load_delegation_step_order_overlay({}, store=_Store(None)) is None


def test_the_loader_reads_a_valid_store_document() -> None:
    document = {
        "code_engine_order": ["lab", "glm"],
        "engine_programs": {"lab": None, "glm": "sh"},
    }
    assert load_delegation_step_order_overlay({}, store=_Store(document)) == (
        ModelDelegationStepOrderOverlay(
            code_engine_order=("lab", "glm"), engine_programs={"lab": None, "glm": "sh"}
        )
    )


def test_the_loader_refuses_an_invalid_store_document() -> None:
    document = {"code_engine_order": [], "engine_programs": {"lab": None, "glm": "sh"}}
    with pytest.raises(NodeOverlayError) as caught:
        load_delegation_step_order_overlay({}, store=_Store(document))
    assert not isinstance(caught.value, NodeOverlayNotFoundError)
