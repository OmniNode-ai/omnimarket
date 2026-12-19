# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scalar value overlay model accepts one string value and refuses anything else (OMN-21261)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_registry_documents import (
    ModelScalarValueOverlay,
    ModelVocabularyOverlay,
)

pytestmark = pytest.mark.unit

ARN = "arn:aws:iam::123456789012:role/example-reader"


def test_a_string_value_loads() -> None:
    assert (
        ModelScalarValueOverlay.model_validate(
            {"schema_version": 1, "value": ARN}
        ).value
        == ARN
    )


@pytest.mark.parametrize(
    "document",
    [
        {"schema_version": 1},
        {"schema_version": 1, "value": ""},
        {"schema_version": 1, "value": f" {ARN}"},
        {"schema_version": 1, "value": f"{ARN}\n"},
        {"schema_version": 1, "value": ["a"]},
        {"schema_version": 1, "value": 3},
        {"schema_version": 1, "value": ARN, "stray": "x"},
        {"schema_version": 2, "value": ARN},
    ],
)
def test_anything_else_refuses(document: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ModelScalarValueOverlay.model_validate(document)


def test_the_vocabulary_model_still_refuses_a_scalar() -> None:
    with pytest.raises(ValidationError):
        ModelVocabularyOverlay.model_validate({"schema_version": 1, "value": ARN})
