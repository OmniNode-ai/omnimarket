# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28657 -- a request may name a byte count, a receipt may carry output facts,
and the models refuse facts that contradict themselves."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_lab_work_unit_effect.models.model_lab_work_unit import (
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)

pytestmark = pytest.mark.unit

REQUEST: dict[str, Any] = {
    "work_unit_id": "lw-0123456789abcdef",
    "target_host": "h1",
    "repo": "OmniNode-ai/omnimarket",
    "commit_sha": "a" * 40,
    "argv": ["uv", "run"],
    "lane": "lane-x",
}
RECEIPT: dict[str, Any] = {
    "work_unit_id": "lw-0123456789abcdef",
    "target_host": "h1",
    "host": "h1",
    "repo": "OmniNode-ai/omnimarket",
    "commit_sha": "a" * 40,
    "status": "completed",
}


def facts(execution: str = "started", *counts: Any) -> dict[str, Any]:
    names = (
        "source_bytes",
        "sent_source_bytes",
        "omitted_source_bytes",
        "representation",
    )
    return {"execution": execution, **dict(zip(names, counts, strict=False))}


def receipt(**changes: Any) -> ModelLabWorkUnitReceipt:
    return ModelLabWorkUnitReceipt.model_validate({**RECEIPT, **changes})


def test_a_request_may_name_a_positive_byte_count() -> None:
    named = ModelLabWorkUnitRequest.model_validate(
        {**REQUEST, "receipt_output_bytes": 7}
    )
    assert named.receipt_output_bytes == 7
    assert named.model_dump(mode="json")["receipt_output_bytes"] == 7


@pytest.mark.parametrize("value", [0, -1, True, "5"])
def test_the_byte_count_is_a_positive_integer(value: object) -> None:
    ModelLabWorkUnitRequest.model_validate({**REQUEST, "receipt_output_bytes": 1})
    with pytest.raises(ValidationError, match="receipt_output_bytes"):
        ModelLabWorkUnitRequest.model_validate(
            {**REQUEST, "receipt_output_bytes": value}
        )


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"output_facts": facts("started", 5, 3, 1, "utf-8")}, "sent plus omitted"),
        ({"output_facts": facts("started", 5)}, "stand together"),
        ({"output_facts": facts("started", -1, 0, 0, "utf-8")}, "greater than"),
        (
            {
                "status": "infra_error",
                "output_facts": facts("unknown", 0, 0, 0, "utf-8"),
            },
            "only for a started unit",
        ),
        (
            {"output_tail": "x", "output_facts": facts("started", 1, 0, 1, "utf-8")},
            "empty exactly when",
        ),
        ({"output_facts": facts("started", 1, 1, 0, "utf-8")}, "empty exactly when"),
        (
            {"output_facts": facts("started", 1, 1, 0, "utf-8+escaped")},
            "empty exactly when",
        ),
        (
            {
                "output_tail": "\\xff",
                "output_facts": facts("started", 0, 0, 0, "utf-8+escaped"),
            },
            "empty exactly when",
        ),
        (
            {"output_tail": "ab", "output_facts": facts("started", 1, 1, 0, "utf-8")},
            "encode to the sent byte count",
        ),
        ({"output_tail": "x", "output_facts": facts("started")}, "without byte counts"),
        (
            {
                "status": "refused",
                "output_facts": facts("started", 0, 0, 0, "utf-8"),
            },
            "refused unit was not started",
        ),
        (
            {"status": "refused", "output_facts": facts("unknown")},
            "refused unit was not started",
        ),
        ({"output_facts": facts("not_started")}, "was started"),
        (
            {"status": "timed_out", "output_facts": facts("unknown")},
            "was started",
        ),
    ],
)
def test_a_receipt_that_contradicts_itself_is_refused(
    changes: dict[str, Any], reason: str
) -> None:
    with pytest.raises(ValidationError, match=reason):
        receipt(**changes)


def test_facts_that_agree_are_accepted() -> None:
    cut = receipt(
        output_tail="é", output_facts=facts("started", 9, 2, 7, "utf-8")
    ).output_facts
    assert cut is not None
    assert cut.omitted_source_bytes == 7
    assert (
        receipt(status="refused", output_facts=facts("not_started")).output_facts
        is not None
    )


def test_the_length_rule_holds_only_without_facts() -> None:
    long = "a" * 8001
    with pytest.raises(ValidationError, match="without output_facts"):
        receipt(output_tail=long)
    whole = receipt(
        output_tail=long, output_facts=facts("started", 8001, 8001, 0, "utf-8")
    )
    assert whole.output_tail == long
