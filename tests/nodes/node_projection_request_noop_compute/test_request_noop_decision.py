# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28681 AC1: whether a delivery that wrote no row did so by design.

The rows the rule names one by one: the single row that attests, then that row
with each of its six facts turned the other way. The table is written by hand.
"""

from __future__ import annotations

import importlib

import pytest

pytestmark = pytest.mark.unit

_NODE = "omnimarket.nodes.node_projection_request_noop_compute"

# is_request, projected, has_tenant, has_run_id, has_prompt, held
_ROWS = [
    ((True, False, True, True, True, True), {"projection_noop_reason": "skipped"}),
    ((False, False, True, True, True, True), {}),
    ((True, True, True, True, True, True), {}),
    ((True, False, False, True, True, True), {}),
    ((True, False, True, False, True, True), {}),
    ((True, False, True, True, False, True), {}),
    ((True, False, True, True, True, False), {}),
]


@pytest.mark.parametrize(("facts", "expected"), _ROWS)
def test_the_rule_row(facts: tuple[bool, ...], expected: dict[str, str]) -> None:
    models = importlib.import_module("omnimarket.models.model_projection_request_noop")
    handlers = importlib.import_module(f"{_NODE}.handlers")
    is_request, projected, has_tenant, has_run_id, has_prompt, held = facts
    request = models.ModelProjectionRequestNoopComputeRequest(
        facts=models.ModelRequestNoopFacts(
            is_request=is_request,
            projected=projected,
            has_tenant=has_tenant,
            has_run_id=has_run_id,
            has_prompt=has_prompt,
            held=held,
        )
    )
    result = handlers.HandlerProjectionRequestNoopCompute().handle(request)
    assert (
        result.request_noop.model_dump(exclude_none=True, mode="json", by_alias=True)
        == expected
    )
